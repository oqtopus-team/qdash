"""Mount the API routes ``qdash.plugins`` plugins contribute.

Each ``ApiRouteSpec`` is mounted under ``/plugins/<plugin id><prefix>`` (``/api/plugins/...``
behind the API root path), behind the same authentication as the core protected routers,
and left out of the OpenAPI document so the generated clients do not depend on which
plugins are installed. A target is a FastAPI ``APIRouter`` or a callable returning one; the
callable receives the plugin's ``plugins.yaml`` config when it takes a ``config`` parameter.

A plugin whose id is reserved for core routes, such as ``agent-tools``, gets no routes, so it
can never shadow ``/plugins/agent-tools``. Route groups may share a prefix; a group that would
serve a method and path another plugin route group already serves is skipped. Mounting is fail-open: a plugin whose router cannot be imported or built is logged and
skipped, so one broken plugin never stops the API from starting. The log describes the
failure with :func:`~qdash.common.plugins.errors.describe_error`, never with its message or
traceback, which may quote a secret from the plugin's config.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

from fastapi.routing import APIRouter, _IncludedRouter
from starlette.routing import Route, WebSocketRoute

from qdash.common.plugins import RESERVED_PLUGIN_IDS, iter_route_specs, plugin_origin
from qdash.common.plugins.errors import PluginTargetError, describe_error
from qdash.common.plugins.targets import call_with_config, import_target

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastapi import FastAPI
    from fastapi.params import Depends

    from qdash.plugin_sdk import ApiRouteSpec, PluginSpec

__all__ = ["PLUGIN_ROUTES_PREFIX", "mount_plugin_routes", "plugin_route_prefix"]

logger = logging.getLogger(__name__)

PLUGIN_ROUTES_PREFIX: Final = "/plugins"


def plugin_route_prefix(spec: PluginSpec, route: ApiRouteSpec) -> str:
    """Return the path a plugin's route group is mounted under."""
    return f"{PLUGIN_ROUTES_PREFIX}/{spec.id}{route.prefix}"


def _load_router(spec: PluginSpec, route: ApiRouteSpec) -> APIRouter:
    """Import the route target and return its router.

    Raises:
        PluginTargetError: The target is neither an ``APIRouter`` nor a callable returning one.
        Exception: Importing or calling the target failed.
    """
    target = import_target(route.target)
    if not isinstance(target, APIRouter) and callable(target):
        target = call_with_config(spec, target)
    if not isinstance(target, APIRouter):
        msg = (
            f"Route target {route.target!r} is {type(target).__name__}, not an APIRouter or "
            "a callable returning one"
        )
        raise PluginTargetError(msg)
    return target


def _route_keys(router: APIRouter, prefix: str) -> set[tuple[str, str]]:
    """Return the ``(method, full path)`` pairs ``router`` serves when mounted under ``prefix``.

    FastAPI keeps a router added with ``include_router`` as one ``_IncludedRouter`` entry
    instead of copying its routes, so nested routers are walked with their include prefix.
    """
    keys: set[tuple[str, str]] = set()
    for route in router.routes:
        if isinstance(route, _IncludedRouter):
            nested_prefix = prefix + route.include_context.prefix
            keys |= _route_keys(route.original_router, nested_prefix)
        elif isinstance(route, Route):
            keys.update((method, prefix + route.path) for method in route.methods or ())
        elif isinstance(route, WebSocketRoute):
            keys.add(("WEBSOCKET", prefix + route.path))
    return keys


def mount_plugin_routes(app: FastAPI, dependencies: Sequence[Depends]) -> list[str]:
    """Mount every enabled plugin's route groups on ``app``; return the mounted prefixes."""
    try:
        routes = iter_route_specs()
    except Exception as error:
        logger.warning(
            "Plugin API routes cannot be listed; none are mounted: %s", describe_error(error)
        )
        return []
    mounted: list[str] = []
    served: set[tuple[str, str]] = set()
    for spec, route in routes:
        prefix = plugin_route_prefix(spec, route)
        if spec.id in RESERVED_PLUGIN_IDS:
            logger.error(
                "Skipping route %r of the %s: plugin id %r is reserved for core API routes "
                "under %s",
                route.name,
                plugin_origin(spec),
                spec.id,
                PLUGIN_ROUTES_PREFIX,
            )
            continue
        try:
            router = _load_router(spec, route)
            keys = _route_keys(router, prefix)
            collisions = keys & served
            if collisions:
                method, path = min(collisions)
                logger.error(
                    "Skipping route %r of the %s: %s %s is already served by another plugin "
                    "route group",
                    route.name,
                    plugin_origin(spec),
                    method,
                    path,
                )
                continue
            app.include_router(
                router,
                prefix=prefix,
                tags=[f"plugin-{spec.id}"],
                dependencies=list(dependencies),
                include_in_schema=False,
            )
        except Exception as error:
            logger.warning(
                "Skipping route %r of the %s: it cannot be mounted: %s",
                route.name,
                plugin_origin(spec),
                describe_error(error),
            )
            continue
        served.update(keys)
        mounted.append(prefix)
    return mounted
