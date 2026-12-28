"""The startup plan of a managed local instance and the steps that carry it out.

:class:`Plan` holds everything :func:`qdash.runtime.local.runner.prepare` resolved, and
:func:`build_steps` turns it into the services and one-shot tasks that
:class:`qdash.runtime.supervisor.Supervisor` starts, in order.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from qdash.common.capabilities import AGENT_RUNTIME_URL_ENV
from qdash.runtime.binaries.vite import api_env_for_vite, vite_service
from qdash.runtime.dev_reload import WorkerReload
from qdash.runtime.instance import InstanceLayout, SupervisorError
from qdash.runtime.local.agent_runtime import AgentRuntimePlan, agent_runtime_service
from qdash.runtime.local.caddy import PROXIED_API_SERVICE, ProxyPlan, caddy_service
from qdash.runtime.local.env import DEMO_BACKEND, LOOPBACK, service_env, worker_env
from qdash.runtime.local.mcp import McpPlan, mcp_service
from qdash.runtime.local.ports import Ports, url_host
from qdash.runtime.supervisor import ServiceSpec, Step, TaskSpec

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qdash.runtime.local.mongo import MongoCredentials
    from qdash.runtime.local.runner import LocalOptions
    from qdash.runtime.port_lock import PortLock
    from qdash.runtime.server import ServerOptions

DEFAULT_WORK_POOL = "user-flows-pool"
"""As in ``qdash.common.work_pools``; repeated so the summary imports no workflow code."""


def http_ready(url: str) -> Callable[[], bool]:
    """A readiness check: ``url`` answers 200."""

    def check() -> bool:
        import httpx

        try:
            return httpx.get(url, timeout=2.0).status_code == 200
        except httpx.HTTPError:
            return False

    return check


def api_argv(server: ServerOptions, ui_dir: Path | None, port: int) -> list[str]:
    """``qdash server start --external`` for the managed API/UI child."""
    argv = [
        sys.executable, "-m", "qdash.cli", "server", "start", "--external",
        "--skip-migrations", "--no-banner", "--host", server.host, "--port", str(port),
        "--workers", str(server.workers or 1),
    ]  # fmt: skip
    if server.dev:
        argv.append("--dev")
    elif server.reload:
        argv.append("--reload")
    if ui_dir is not None:
        argv += ["--ui-dir", str(ui_dir)]
    elif server.ui is False:
        argv.append("--no-ui")
    return argv


def bootstrap_argv(
    layout: InstanceLayout, *, demo: bool, workflow: bool = False, seeded: bool = False
) -> list[str]:
    """``python -m qdash.runtime.bootstrap`` for the instance in ``layout``."""
    argv = [
        sys.executable, "-m", "qdash.runtime.bootstrap",
        "--credentials-file", str(layout.admin_credentials_file),
    ]  # fmt: skip
    if demo:
        argv.append("--demo")
        if workflow:
            argv.append("--demo-workflow")
        if seeded:
            argv.append("--demo-seeded")
    return argv


def prefect_argv(port: int) -> list[str]:
    """``prefect server start`` on the loopback interface."""
    return [
        sys.executable, "-m", "prefect", "server", "start", "--host", LOOPBACK, "--port", str(port),
    ]  # fmt: skip


@dataclass(frozen=True)
class Plan:
    """Everything resolved before the first process starts."""

    layout: InstanceLayout
    ports: Ports
    mongod: Path
    mongod_version: str
    credentials: MongoCredentials
    ui_dir: Path | None
    ui_checkout: Path | None = None
    """The source checkout whose Vite dev server runs, with ``ports.ui_dev``."""
    bun: str = "bun"
    default_backend: str | None = None
    """The ``DEFAULT_BACKEND`` of the children, when ``--demo`` chose one
    (:func:`qdash.runtime.local.runner.demo_default_backend`)."""
    proxy: ProxyPlan | None = None
    """The managed Caddy, with ``ports.api_internal``; None with ``--no-proxy``."""
    mcp: McpPlan | None = None
    """The managed ``qdash-mcp``, with ``ports.mcp_internal``; None when it does not run."""
    agent: AgentRuntimePlan | None = None
    """The managed Agent Runtime, with ``ports.agent_internal``; None when it does not run."""
    port_lock: PortLock | None = None
    """The reservation of ``ports.api`` that
    :func:`qdash.runtime.local.runner.run_local_server` holds for Caddy."""

    @property
    def agent_mcp(self) -> bool:
        """Whether the managed Agent Runtime serves ``/mcp``."""
        return self.agent is not None and self.agent.serves_mcp

    @property
    def managed_mcp(self) -> bool:
        """Whether this instance serves ``/mcp`` itself."""
        return self.mcp is not None or self.agent_mcp


def build_steps(plan: Plan, server: ServerOptions, local: LocalOptions) -> list[Step]:
    """The startup steps, in order."""
    from qdash.runtime.binaries.mongod import DATA_MARKER_NAME
    from qdash.runtime.local.mongo import bootstrap_auth, mongo_ping, mongod_argv

    layout, ports = plan.layout, plan.ports
    vite_port = ports.ui_dev if plan.ui_checkout is not None else None
    host = url_host(server.host)
    plain_env, db_env = (
        service_env(
            layout,
            ports,
            credentials,
            dev=server.dev,
            ui_port=vite_port,
            isolated_demo=local.isolated_demo,
            proxy=plan.proxy is not None,
            managed_mcp=plan.managed_mcp,
            public_host=host,
        )
        for credentials in (None, plan.credentials)
    )
    if plan.default_backend is not None:
        db_env["DEFAULT_BACKEND"] = plan.default_backend
    elif local.demo and not db_env.get("DEFAULT_BACKEND", "").strip():
        db_env["DEFAULT_BACKEND"] = DEMO_BACKEND
    public_url = f"http://{host}:{ports.api}"
    api_url, api_port, api_ui_dir = public_url, ports.api, plan.ui_dir
    api_env = dict(db_env)
    api_server = server
    if plan.proxy is not None:
        if ports.api_internal is None:
            msg = "the API behind Caddy needs a port of its own"
            raise SupervisorError(msg)
        api_port, api_ui_dir = ports.api_internal, None
        api_url = f"http://{LOOPBACK}:{api_port}"
        api_server = replace(server, host=LOOPBACK, ui=False, ui_dir=None)
        # uvicorn takes the browser's scheme from Caddy's X-Forwarded-Proto only when it
        # trusts the peer; an inherited value could name another proxy.
        api_env["FORWARDED_ALLOW_IPS"] = LOOPBACK
    elif vite_port is not None:
        # The managed Vite serves the UI; the API serves only /api, for that Vite's origin.
        api_server = replace(server, ui=False)
        api_env = api_env_for_vite(db_env, host, vite_port)
    steps: list[Step] = [
        ServiceSpec(
            name="MongoDB",
            argv=mongod_argv(plan.mongod, layout.mongo_dbpath, ports.mongo),
            env=plain_env,
            log_name="mongod.log",
            ready=lambda: mongo_ping(ports.mongo),
            ready_timeout=90.0,
            stop_timeout=30.0,
            after_ready=lambda: bootstrap_auth(
                ports.mongo,
                plan.credentials,
                layout.mongo_dir / DATA_MARKER_NAME,
                plan.mongod_version,
            ),
            address=f"{LOOPBACK}:{ports.mongo}",
            starting_message=f"Starting MongoDB {plan.mongod_version}",
            ready_message="MongoDB ready (access control on)",
        ),
        ServiceSpec(
            name="Prefect server",
            argv=prefect_argv(ports.prefect),
            env=plain_env,
            log_name="prefect-server.log",
            ready=http_ready(f"http://{LOOPBACK}:{ports.prefect}/api/health"),
            ready_timeout=180.0,
            address=f"http://{LOOPBACK}:{ports.prefect}",
            starting_message="Starting Prefect server (SQLite)",
            ready_message="Prefect server ready",
        ),
    ]
    if not server.skip_migrations:
        steps.append(
            TaskSpec(
                name="Database migrations",
                argv=[sys.executable, "-m", "qdash.dbmodel.migration", "run", "--execute"],
                env=db_env,
                log_name="migrations.log",
                starting_message="Applying database migrations",
                done_message="Database migrations applied",
            )
        )
    demo_workflow = server.dev and local.isolated_demo and local.worker
    setup = "Local admin"
    if local.demo:
        setup += ", demo chip and workflow" if demo_workflow else " and demo chip"
    steps.append(
        TaskSpec(
            name="First-run setup",
            argv=bootstrap_argv(
                layout, demo=local.demo, workflow=demo_workflow, seeded=local.demo_seeded
            ),
            env=db_env,
            log_name="bootstrap.log",
            starting_message=f"Checking the {setup.lower()}",
            done_message=f"{setup} ready",
        )
    )
    steps.append(
        ServiceSpec(
            name="QDash API/UI" if plan.proxy is None else PROXIED_API_SERVICE,
            argv=api_argv(api_server, api_ui_dir, api_port),
            env=api_env,
            log_name="server.log",
            ready=http_ready(f"{api_url}/api/health"),
            ready_timeout=180.0,
            address=api_url,
            starting_message="Starting QDash API" + (" and web UI" if api_ui_dir else ""),
            ready_message="QDash API" + (" and web UI" if api_ui_dir else "") + " ready",
        )
    )
    if plan.ui_checkout is not None and vite_port is not None:
        steps.append(
            vite_service(
                bun=plan.bun,
                checkout=plan.ui_checkout,
                host=server.host if plan.proxy is None else LOOPBACK,
                url_host=host if plan.proxy is None else LOOPBACK,
                port=vite_port,
                env=plain_env,
                api_url=api_url if plan.proxy is None else "",
                ready=http_ready,
            )
        )
    if plan.agent is not None:
        if ports.agent_internal is None:
            msg = "the managed Agent Runtime needs a port of its own"
            raise SupervisorError(msg)
        steps.append(
            agent_runtime_service(
                plan.agent,
                layout,
                base_env=plain_env,
                api_port=api_port,
                public_url=public_url,
                agent_port=ports.agent_internal,
                ready=http_ready,
            )
        )
    if plan.proxy is not None:
        # Only an Agent Runtime the user names is an upstream of /mcp by its address; whether the
        # managed one serves it is mcp_port, so --no-mcp holds for it too.
        caddy_base = dict(plain_env)
        if plan.agent is not None:
            del caddy_base[AGENT_RUNTIME_URL_ENV]
        if plan.mcp is not None:
            if ports.mcp_internal is None:
                msg = "the managed qdash-mcp needs a port of its own"
                raise SupervisorError(msg)
            steps.append(
                mcp_service(
                    plan.mcp,
                    base_env=plain_env,
                    api_port=api_port,
                    public_url=public_url,
                    mcp_port=ports.mcp_internal,
                    ready=http_ready,
                )
            )
        steps.append(
            caddy_service(
                plan.proxy,
                layout,
                base_env=caddy_base,
                host=server.host,
                public_url=public_url,
                port=ports.api,
                api_port=api_port,
                prefect_port=ports.prefect,
                ui_dir=plan.ui_dir,
                vite_port=vite_port,
                mcp_port=ports.agent_internal if plan.agent_mcp else ports.mcp_internal,
                ready=http_ready,
                port_lock=plan.port_lock,
                watch=server.dev,
            )
        )
    if local.worker:
        w_env = worker_env(db_env)
        steps.append(
            ServiceSpec(
                name="QDash worker",
                reload_requested=WorkerReload(w_env) if server.dev else None,
                argv=[sys.executable, "-m", "qdash.cli", "worker", "start"],
                env=w_env,
                # The worker writes its own worker.log there (RotatingFileHandler).
                log_name="worker-stdout.log",
                ready=lambda: True,
                stop_timeout=20.0,
                address=f"pool {DEFAULT_WORK_POOL}",
                starting_message="Starting QDash worker",
                ready_message="QDash worker started",
            )
        )
    return steps
