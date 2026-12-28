"""The web UI's Vite dev server that ``qdash server start --dev`` runs from a source checkout.

The local runtime (:mod:`qdash.runtime.local.runner`) runs it as one more supervised service, after
the API: ``bun run --cwd <checkout>/ui dev`` on the instance's own port, with ``API_URL``
pointing ``/runtime-config.js`` at that instance's API, so instances in separate worktrees
never call each other. Behind the managed Caddy, Vite listens on loopback and the UI calls
``/api`` on its own origin. With ``--no-proxy`` browsers open Vite itself; the API then serves
only ``/api`` and allows the Vite origin through ``API_CORS_ORIGINS``.
"""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING

from qdash.runtime.instance import SupervisorError
from qdash.runtime.supervisor import ServiceSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from qdash.runtime.server import ServerOptions

VITE_SERVICE = "Vite dev server"
WILDCARD_HOSTS = frozenset({"0.0.0.0", "::", ""})  # noqa: S104 - compared, never bound here
"""Bind addresses that name no single address a browser could open the UI on."""


def managed_ui_checkout(server: ServerOptions) -> Path | None:
    """The source checkout whose Vite dev server ``--dev`` runs, or None when it runs none.

    ``--dev`` runs it from the checkout an editable install runs from, unless ``--no-ui``
    serves the API alone or ``--ui-dir`` names a built UI to serve instead.
    """
    if not server.dev or server.ui is False or server.ui_dir is not None:
        return None
    from qdash.runtime.server import checkout_root

    root = checkout_root()
    if root is None or not (root / "ui" / "package.json").is_file():
        return None
    return root


def validate_vite_options(
    server: ServerOptions, ui_dev_port: int | None, *, proxy: bool = False
) -> bool:
    """Whether the Vite dev server runs; raise ``ServerOptionsError`` for options it rejects.

    Without the managed Caddy (``proxy``), a wildcard ``--host`` is refused: the UI would have
    to name one address for the API and the API one origin for the UI, and a wildcard is
    neither. Caddy serves both from one origin, whatever the address.
    """
    from qdash.runtime.server import ServerOptionsError

    managed = managed_ui_checkout(server) is not None
    if ui_dev_port is not None and not managed:
        msg = (
            "--ui-dev-port needs --dev in a source checkout, without --no-ui or --ui-dir: "
            "only then does QDash run the Vite dev server"
        )
        raise ServerOptionsError(msg)
    if managed and not proxy and server.host in WILDCARD_HOSTS:
        shown = server.host or "''"
        msg = (
            f"--dev --no-proxy opens the web UI's Vite dev server, which cannot use --host {shown}: "
            "leave out --no-proxy, pass the address browsers open it on (for example --host "
            "192.0.2.10), or pass --no-ui or --ui-dir to run no Vite dev server"
        )
        raise ServerOptionsError(msg)
    return managed


def check_vite_tools(checkout: Path, environ: Mapping[str, str] | None = None) -> str:
    """The ``bun`` to run Vite with; raise :class:`SupervisorError` when it cannot run.

    Bun installs the root workspace, so the Vite+ CLI is in ``node_modules`` of the
    checkout or of ``ui/``.
    """
    env = os.environ if environ is None else environ
    bun = shutil.which("bun", path=env.get("PATH"))
    if bun is None:
        msg = (
            f"--dev runs the web UI's Vite dev server from {checkout / 'ui'}, but bun is not "
            "on PATH; install Bun (see the developer setup guide), or pass --no-ui to serve "
            "the API alone"
        )
        raise SupervisorError(msg)
    if not any((checkout / sub / "node_modules").is_dir() for sub in (".", "ui")):
        msg = (
            "--dev runs the web UI's Vite dev server, but its dependencies are not installed; "
            f"run `bun install` in {checkout}, or pass --no-ui to serve the API alone"
        )
        raise SupervisorError(msg)
    return bun


def vite_argv(bun: str, checkout: Path, host: str, port: int) -> list[str]:
    """``bun run --cwd <checkout>/ui dev`` on ``host`` and exactly ``port``."""
    return [
        bun, "run", "--cwd", str(checkout / "ui"), "dev",
        "--host", host, "--port", str(port), "--strictPort",
    ]  # fmt: skip


def vite_env(base: Mapping[str, str], api_url: str, port: int) -> dict[str, str]:
    """The Vite child's environment: ``/runtime-config.js`` points the UI at ``api_url``.

    An empty ``api_url`` is the UI's own origin, behind Caddy.
    """
    env = dict(base)
    # vite.config.ts reads PORT before UI_DEV_PORT, and the API URL under older names too.
    for name in ("PORT", "NEXT_PUBLIC_API_URL", "VITE_API_URL"):
        env.pop(name, None)
    env["API_URL"] = f"{api_url}/api"
    env["UI_DEV_PORT"] = str(port)
    return env


def api_env_for_vite(api_env: Mapping[str, str], url_host: str, port: int) -> dict[str, str]:
    """``api_env`` with the Vite origin on ``url_host`` and ``port`` allowed through CORS."""
    from qdash.runtime.server import dev_cors_environment

    extra_hosts = () if url_host in {"localhost", "127.0.0.1"} else (url_host,)
    env = dict(api_env)
    env |= dev_cors_environment(api_env, ui_dev_port=port, ui_dev_hosts=extra_hosts)
    env["UI_DEV_PORT"] = str(port)
    return env


def vite_service(
    *,
    bun: str,
    checkout: Path,
    host: str,
    url_host: str,
    port: int,
    env: Mapping[str, str],
    api_url: str,
    ready: Callable[[str], Callable[[], bool]],
) -> ServiceSpec:
    """The supervised Vite service; ``ready(url)`` builds its readiness check."""
    url = f"http://{url_host}:{port}"
    return ServiceSpec(
        name=VITE_SERVICE,
        argv=vite_argv(bun, checkout, host, port),
        env=vite_env(env, api_url, port),
        log_name="vite.log",
        ready=ready(f"{url}/runtime-config.js"),
        ready_timeout=120.0,
        address=url,
        starting_message="Starting the web UI (Vite dev server, hot reload)",
        ready_message="Web UI (Vite dev server) ready",
    )
