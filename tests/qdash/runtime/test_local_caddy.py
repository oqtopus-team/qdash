"""The managed Caddy of ``qdash server start``: ports, environment, files, and summary.

``tests/infra/test_caddy_proxy.py`` runs a real Caddy with this environment.
"""

from __future__ import annotations

import io
import json
import socket
import threading
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.runtime import console, server
from qdash.runtime.binaries import caddy, vite
from qdash.runtime.binaries.caddy import CaddyError
from qdash.runtime.config_view import settings_from
from qdash.runtime.instance import InstanceLayout, InstanceState, SupervisorError
from qdash.runtime.local import caddy as local_caddy
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import ports as local_ports
from qdash.runtime.local import runner as local
from qdash.runtime.local.caddy import CADDY_SERVICE, PROXIED_API_SERVICE, ProxyPlan
from qdash.runtime.local.mcp import McpPlan
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.processes import ProcessRecord
from qdash.runtime.server import ServerOptions
from qdash.runtime.supervisor import ServiceSpec, StartupError

if TYPE_CHECKING:
    from collections.abc import Iterator

PASSWORD = "not-a-real-password"  # noqa: S105 - a test value
PORTS = Ports(api=15715, prefect=14200, mongo=17018, api_internal=16715)
INHERITED = (
    "QDASH_PORT", "API_PORT", "UI_PORT", "CLIENT_URL", "QDASH_PREFECT_PUBLIC_URL", "API_CORS_ORIGINS", "ENV", "TIMEZONE",
    "DEFAULT_THEME", "NEXT_PUBLIC_DEFAULT_THEME", "PREFECT_SERVER_UI_STATIC_DIRECTORY",
    "QDASH_MCP_URL", "PI_AGENT_RUNTIME_URL",
)  # fmt: skip


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(caddy.CADDY_PATH_ENV, raising=False)
    for name in INHERITED:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def plan(tmp_path: Path) -> Plan:
    layout = InstanceLayout(tmp_path / "home")
    layout.create()
    return Plan(
        layout=layout,
        ports=PORTS,
        mongod=Path("/opt/mongodb/bin/mongod"),
        mongod_version="9.0.8",
        credentials=MongoCredentials("qdash-local", PASSWORD),
        ui_dir=Path("/ui/dist"),
        proxy=ProxyPlan(Path("/opt/caddy"), "2.11.9", Path("/caddy/Caddyfile")),
    )


def _steps(
    plan: Plan, options: ServerOptions | None = None, local_options: LocalOptions | None = None
) -> dict[str, Any]:
    steps = local_plan.build_steps(
        plan, options or ServerOptions(), local_options or LocalOptions()
    )
    return {step.name: step for step in steps}


@pytest.fixture
def listener() -> Iterator[int]:
    """A port of 127.0.0.1 something already listens on."""
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        yield int(taken.getsockname()[1])


def test_caddy_is_the_only_public_service(plan: Plan) -> None:
    steps = _steps(plan, ServerOptions(host="192.0.2.5"))
    assert list(steps) == [
        "MongoDB", "Prefect server", "Database migrations", "First-run setup",
        PROXIED_API_SERVICE, CADDY_SERVICE, "QDash worker",
    ]  # fmt: skip

    api = steps[PROXIED_API_SERVICE]
    assert api.argv[api.argv.index("--host") + 1] == "127.0.0.1"
    assert api.argv[api.argv.index("--port") + 1] == "16715"
    assert "--no-ui" in api.argv
    assert "--ui-dir" not in api.argv
    assert api.address == "http://127.0.0.1:16715"
    assert api.env["API_PORT"] == "15715", "API_PORT stays the port browsers use"
    assert api.env["FORWARDED_ALLOW_IPS"] == "127.0.0.1"

    caddy = steps[CADDY_SERVICE]
    assert caddy.argv == [
        "/opt/caddy", "run", "--config", "/caddy/Caddyfile", "--adapter", "caddyfile",
    ]  # fmt: skip
    assert caddy.address == "http://192.0.2.5:15715"
    assert caddy.log_name == "caddy.log"


def test_the_caddyfile_variables_point_at_this_instance(plan: Plan) -> None:
    env = _steps(plan)[CADDY_SERVICE].env
    layout = plan.layout
    assert env["QDASH_LISTEN_ADDR"] == ":15715", "a host name here would filter the Host header"
    assert env["QDASH_LISTEN_HOST"] == "127.0.0.1"
    assert env["QDASH_STATIC_ROOT"] == "/ui/dist"
    assert env["QDASH_RUNTIME_CONFIG_DIR"] == str(layout.run_dir)
    assert env["QDASH_API_UPSTREAM"] == "127.0.0.1:16715"
    assert env["QDASH_PREFECT_UPSTREAM"] == "127.0.0.1:14200"
    assert env["XDG_CONFIG_HOME"].startswith(str(layout.home))
    assert env["XDG_DATA_HOME"].startswith(str(layout.home))
    assert PASSWORD not in env.values()


def test_mcp_requests_never_leave_the_instance(plan: Plan, monkeypatch: pytest.MonkeyPatch) -> None:
    """They carry bearer tokens; without an MCP server, the instance's own API answers 404."""
    monkeypatch.delenv("PI_AGENT_RUNTIME_URL", raising=False)
    monkeypatch.setenv("QDASH_AGENT_RUNTIME_UPSTREAM", "agent-runtime:8002")
    env = _steps(plan)[CADDY_SERVICE].env
    assert env["QDASH_AGENT_RUNTIME_UPSTREAM"] == env["QDASH_API_UPSTREAM"]


@pytest.mark.parametrize(
    ("url", "upstream"),
    [
        ("http://127.0.0.1:8002", "http://127.0.0.1:8002"),
        ("https://runtime.example.com/", "https://runtime.example.com:443"),
        ("http://[::1]:9000", "http://[::1]:9000"),
    ],
)
def test_mcp_goes_to_the_external_agent_runtime(
    plan: Plan, monkeypatch: pytest.MonkeyPatch, url: str, upstream: str
) -> None:
    monkeypatch.setenv("PI_AGENT_RUNTIME_URL", url)
    monkeypatch.setenv("QDASH_AGENT_RUNTIME_UPSTREAM", "agent-runtime:8002")
    assert _steps(plan)[CADDY_SERVICE].env["QDASH_AGENT_RUNTIME_UPSTREAM"] == upstream


def test_a_blank_agent_runtime_url_keeps_mcp_on_the_api(
    plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PI_AGENT_RUNTIME_URL", "  ")
    env = _steps(plan)[CADDY_SERVICE].env
    assert env["QDASH_AGENT_RUNTIME_UPSTREAM"] == env["QDASH_API_UPSTREAM"]


@pytest.mark.parametrize(
    "url", ["agent-runtime:8002", "http://user:secret@h:1", "http://h:1/path", "http://h:99999"]
)
def test_an_unusable_agent_runtime_url_stops_the_start(
    plan: Plan, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("PI_AGENT_RUNTIME_URL", url)
    with pytest.raises(CaddyError, match="PI_AGENT_RUNTIME_URL") as raised:
        _steps(plan)
    assert "secret" not in str(raised.value)
    assert url not in str(raised.value)


def test_mcp_upstream_without_the_variable_is_the_api() -> None:
    assert local_caddy.mcp_upstream({}, "127.0.0.1:1") == "127.0.0.1:1"


def test_mcp_upstream_prefers_external_servers_to_the_managed_one() -> None:
    api = "127.0.0.1:1"
    assert local_caddy.mcp_upstream({}, api, 8003) == "127.0.0.1:8003"
    agent = {"PI_AGENT_RUNTIME_URL": "http://agent:8002"}
    assert local_caddy.mcp_upstream(agent, api, 8003) == "http://agent:8002"
    both = {**agent, "QDASH_MCP_URL": "http://mcp:9000/mcp"}
    assert local_caddy.mcp_upstream(both, api, 8003) == "http://mcp:9000"


@pytest.mark.parametrize(
    ("host", "bound", "url"),
    [
        ("0.0.0.0", "0.0.0.0", "http://127.0.0.1:15715"),  # noqa: S104 - never bound here
        ("::1", "::1", "http://[::1]:15715"),
        ("[::1]", "::1", "http://[::1]:15715"),
    ],
)
def test_the_listen_host_follows_host(plan: Plan, host: str, bound: str, url: str) -> None:
    caddy = _steps(plan, ServerOptions(host=host))[CADDY_SERVICE]
    assert caddy.env["QDASH_LISTEN_HOST"] == bound
    assert caddy.address == url


def test_prefect_is_served_under_the_proxy_path(plan: Plan) -> None:
    for name, step in _steps(plan).items():
        env = step.env
        assert env["PREFECT_SERVER_UI_SERVE_BASE"] == "/prefect", name
        assert env["PREFECT_SERVER_UI_API_URL"] == "/prefect/api"
        assert env["PREFECT_SERVER_API_CSRF_PROTECTION_ENABLED"] == "true"
        assert env["PREFECT_SERVER_UI_STATIC_DIRECTORY"] == str(plan.layout.prefect_ui_dir)
        assert env["PREFECT_API_URL"] == "http://127.0.0.1:14200/api", "services bypass Caddy"
        assert env["UI_PORT"] == "15715"
        # Settings.prefect_public_url then is <public_url>/prefect.
        assert "QDASH_PREFECT_PUBLIC_URL" not in env


def test_without_a_proxy_the_api_serves_the_public_port(plan: Plan) -> None:
    steps = _steps(replace(plan, proxy=None, ports=replace(PORTS, api_internal=None)))
    assert CADDY_SERVICE not in steps
    api = steps["QDash API/UI"]
    assert api.argv[api.argv.index("--port") + 1] == "15715"
    assert "--ui-dir" in api.argv
    assert "PREFECT_SERVER_UI_SERVE_BASE" not in api.env
    assert "PREFECT_SERVER_UI_STATIC_DIRECTORY" not in api.env
    assert api.env["QDASH_PREFECT_PUBLIC_URL"] == "http://127.0.0.1:14200"


def test_explicit_public_urls_are_kept(plan: Plan, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLIENT_URL", "https://qdash.example")
    monkeypatch.setenv("QDASH_PREFECT_PUBLIC_URL", "https://qdash.example/prefect")
    env = _steps(plan)[PROXIED_API_SERVICE].env
    assert env["CLIENT_URL"] == "https://qdash.example"
    assert "UI_PORT" not in env
    assert env["QDASH_PREFECT_PUBLIC_URL"] == "https://qdash.example/prefect"
    assert env["PREFECT_SERVER_UI_API_URL"] == "/prefect/api"


def test_an_isolated_demo_links_to_its_own_prefect(
    plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIENT_URL", "https://qdash.example")
    monkeypatch.setenv("QDASH_PREFECT_PUBLIC_URL", "https://prefect.example")
    steps = _steps(plan, local_options=LocalOptions(ephemeral=True, demo=True))
    for step in steps.values():
        assert step.env["QDASH_PREFECT_PUBLIC_URL"] == "http://127.0.0.1:15715/prefect"


def test_runtime_config_is_written_to_the_run_directory(
    plan: Plan, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ui_dir = tmp_path / "web"
    ui_dir.mkdir()
    (ui_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")
    ui_dir.chmod(0o555)
    monkeypatch.setenv("ENV", "staging")
    caddy = _steps(replace(plan, ui_dir=ui_dir))[CADDY_SERVICE]
    assert not (plan.layout.run_dir / "runtime-config.js").exists(), "written when Caddy starts"

    assert caddy.before_start is not None
    caddy.before_start()

    text = (plan.layout.run_dir / "runtime-config.js").read_text(encoding="utf-8")
    script, marker = text.splitlines()
    assert marker.startswith("// qdash-instance ")
    config = json.loads(script.removeprefix("window.__QDASH_CONFIG__ = ").rstrip(";"))
    assert config["env"] == "staging"
    assert config["apiUrl"] == "/api"
    assert [path.name for path in ui_dir.iterdir()] == ["index.html"]


def test_without_a_ui_caddy_serves_an_empty_directory(plan: Plan) -> None:
    caddy = _steps(replace(plan, ui_dir=None), ServerOptions(ui=False))[CADDY_SERVICE]
    empty = plan.layout.empty_ui_dir
    assert caddy.env["QDASH_STATIC_ROOT"] == str(empty)
    assert caddy.before_start is not None
    caddy.before_start()
    assert list(empty.iterdir()) == []


def test_a_port_taken_since_the_first_check_stops_the_start(plan: Plan, listener: int) -> None:
    """Caddy would share the port silently (SO_REUSEPORT) with another instance's Caddy."""
    taken = replace(plan, ports=replace(PORTS, api=listener))
    for host in ("127.0.0.1", "0.0.0.0"):  # noqa: S104 - never bound here
        before_start = _steps(taken, ServerOptions(host=host))[CADDY_SERVICE].before_start
        with pytest.raises(StartupError, match=f"port {listener} for .*Caddy.* already in use"):
            before_start()


@pytest.mark.parametrize("name", ['a"b', "a{env.HOME}b", "a\nb"])
def test_paths_the_caddyfile_would_interpret_are_refused(plan: Plan, name: str) -> None:
    with pytest.raises(CaddyError, match="without quotes or braces"):
        _steps(replace(plan, ui_dir=Path("/ui") / name))


def test_a_proxied_plan_needs_a_port_for_the_api(plan: Plan) -> None:
    with pytest.raises(SupervisorError, match="needs a port of its own"):
        _steps(replace(plan, ports=replace(PORTS, api_internal=None)))


def test_dev_proxies_the_managed_vite(plan: Plan, tmp_path: Path) -> None:
    dev = replace(
        plan, ui_dir=None, ui_checkout=tmp_path / "checkout", ports=replace(PORTS, ui_dev=15713)
    )
    steps = _steps(dev, ServerOptions(dev=True, host="0.0.0.0"))  # noqa: S104 - never bound here
    runner = steps["Vite dev server"]
    assert runner.argv[runner.argv.index("--host") + 1] == "127.0.0.1"
    assert runner.env["API_URL"] == "/api", "the UI calls the API on its own origin"
    assert runner.address == "http://127.0.0.1:15713"
    assert steps[CADDY_SERVICE].env["QDASH_UI_UPSTREAM"] == "127.0.0.1:15713"
    assert "--watch" in steps[CADDY_SERVICE].argv
    assert steps["QDash worker"].reload_requested is not None
    assert _steps(plan)["QDash worker"].reload_requested is None
    assert list(steps).index(CADDY_SERVICE) > list(steps).index("Vite dev server")
    api = steps[PROXIED_API_SERVICE]
    assert "--dev" in api.argv
    assert "API_CORS_ORIGINS" not in api.env, "one origin needs no CORS"
    assert api.env["UI_PORT"] == "15715"


def test_dev_behind_caddy_allows_a_wildcard_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vite, "managed_ui_checkout", lambda _server: Path("/checkout"))
    wildcard = ServerOptions(dev=True, host="0.0.0.0")  # noqa: S104 - never bound here
    assert vite.validate_vite_options(wildcard, None, proxy=True) is True
    with pytest.raises(server.ServerOptionsError, match="leave out --no-proxy"):
        vite.validate_vite_options(wildcard, None)


@pytest.mark.parametrize("dev", [False, True])
def test_the_checkout_caddyfiles_are_used_in_place(dev: bool) -> None:
    root = server.checkout_root()
    assert root is not None
    name = "Caddyfile.dev" if dev else "Caddyfile"
    assert local_caddy.resolve_caddyfile(dev=dev) == root / "config" / "caddy" / name


def test_an_installed_wheel_uses_the_bundled_caddyfile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(server, "checkout_root", lambda: None)
    monkeypatch.setattr(local_caddy, "BUNDLED_CADDY_DIR", tmp_path)
    with pytest.raises(CaddyError, match=r"Caddyfile is missing .*--no-proxy"):
        local_caddy.resolve_caddyfile(dev=False)
    (tmp_path / "Caddyfile").touch()
    with pytest.raises(CaddyError, match=r"Caddyfile\.common is missing"):
        local_caddy.resolve_caddyfile(dev=False)
    (tmp_path / "Caddyfile.common").touch()
    assert local_caddy.resolve_caddyfile(dev=False) == tmp_path / "Caddyfile"


def _reporter() -> tuple[io.StringIO, local.ConsoleReporter]:
    stream = io.StringIO()
    return stream, local.ConsoleReporter(console.make_console(stream, colour=False))


def test_prepare_proxy_runs_the_caddy_the_user_names(tmp_path: Path) -> None:
    binary = tmp_path / "caddy"
    binary.write_text("#!/bin/sh\necho 'v2.10.0 h1:x='\n", encoding="utf-8")
    binary.chmod(0o755)
    stream, reporter = _reporter()
    plan = local_caddy.prepare_proxy(str(binary), reporter, dev=False, cancelled=lambda: False)
    assert (plan.caddy, plan.version) == (binary.resolve(), "2.10.0")
    assert "caddy 2.10.0" in stream.getvalue()


@pytest.fixture
def prepared(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str | None]:
    """``local.prepare`` with a fake mongod; the list records each request for a Caddy."""
    from qdash.runtime.binaries import mongod

    requests: list[str | None] = []

    def prepare_proxy(caddy_path: str | None, _reporter: Any, **_kwargs: Any) -> ProxyPlan:
        requests.append(caddy_path)
        return ProxyPlan(Path("/opt/caddy"), "2.11.9", Path("/caddy/Caddyfile"))

    resolved = mongod.ResolvedMongod(tmp_path / "mongod", "cache")
    monkeypatch.setattr(mongod, "resolve_mongod", lambda *_a, **_k: resolved)
    monkeypatch.setattr(mongod, "mongod_version", lambda _path: (9, 0, 8))
    monkeypatch.setattr(local, "check_ports", lambda _ports: None)
    monkeypatch.setattr(local, "prepare_proxy", prepare_proxy)
    qdash_mcp = McpPlan(Path("/opt/qdash-mcp"), "1.12.0")
    monkeypatch.setattr(local, "prepare_mcp", lambda *_a, **_k: qdash_mcp)
    return requests


def _prepare(tmp_path: Path, options: LocalOptions) -> Plan:
    ports = local_ports.resolve_ports(ServerOptions(ui=False), options, {})
    layout = InstanceLayout(tmp_path / "home")
    return local.prepare(ServerOptions(ui=False), options, layout, ports, _reporter()[1])


def test_prepare_resolves_caddy_unless_no_proxy(tmp_path: Path, prepared: list[str | None]) -> None:
    proxied = _prepare(tmp_path, LocalOptions(caddy_path="/my/caddy"))
    assert prepared == ["/my/caddy"]
    assert proxied.proxy is not None
    assert proxied.ports.api_internal is not None

    direct = _prepare(tmp_path, LocalOptions(proxy=False))
    assert prepared == ["/my/caddy"], "--no-proxy neither resolves nor downloads Caddy"
    assert direct.proxy is None
    assert direct.ports.api_internal is None


def test_a_caddy_failure_ends_the_start_with_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepared: list[str | None]
) -> None:
    def unsupported(*_args: Any, **_kwargs: Any) -> ProxyPlan:
        raise CaddyError("no build is pinned; pass --caddy-path or --no-proxy")

    monkeypatch.setattr(local, "prepare_proxy", unsupported)
    stream = io.StringIO()
    status = local.run_local_server(
        ServerOptions(ui=False),
        LocalOptions(home=tmp_path / "home"),
        console.make_console(stream, colour=False),
        stop_event=threading.Event(),
    )
    assert status == 1
    assert "pass --caddy-path or --no-proxy" in stream.getvalue()
    assert prepared == []


def _state(services: list[ProcessRecord], *, ui: bool) -> InstanceState:
    return InstanceState(
        mode="local persistent",
        home="/q",
        ephemeral=False,
        started_at=0.0,
        supervisor=ProcessRecord("Supervisor", 1, None),
        services=services,
        ui=ui,
    )


PROXIED_RECORDS = [
    ProcessRecord("MongoDB", 2, None, "127.0.0.1:17018"),
    ProcessRecord("Prefect server", 3, None, "http://127.0.0.1:14200"),
    ProcessRecord(PROXIED_API_SERVICE, 4, None, "http://127.0.0.1:16715"),
    ProcessRecord(CADDY_SERVICE, 5, None, "http://127.0.0.1:15715"),
]


def test_the_summary_shows_the_public_addresses() -> None:
    states = {record.name: "running" for record in PROXIED_RECORDS} | {"Supervisor": "running"}
    summary = local.summary_from_state(_state(PROXIED_RECORDS, ui=True), states)
    assert [(e.service, e.address, e.pid, e.state) for e in summary.endpoints] == [
        ("Web UI", "http://127.0.0.1:15715", 5, "running"),
        ("API", "http://127.0.0.1:15715/api", 4, "running"),
        ("Prefect", "http://127.0.0.1:15715/prefect", 3, "running"),
        ("MongoDB", "127.0.0.1:17018", 2, "running"),
        ("Proxy (Caddy)", "http://127.0.0.1:15715", 5, "running"),
        ("Supervisor", "-", 1, "running"),
    ]


def test_the_summary_without_a_ui_lists_no_web_ui() -> None:
    summary = local.summary_from_state(_state(PROXIED_RECORDS, ui=False))
    assert "Web UI" not in [endpoint.service for endpoint in summary.endpoints]


def test_the_summary_opens_the_managed_vite_through_caddy() -> None:
    vite_record = ProcessRecord("Vite dev server", 6, None, "http://127.0.0.1:15713")
    summary = local.summary_from_state(_state([*PROXIED_RECORDS, vite_record], ui=False))
    first = summary.endpoints[0]
    assert (first.service, first.address, first.pid) == (
        "Web UI (Vite, hot reload)",
        "http://127.0.0.1:15715",
        6,
    )


def test_a_starting_instance_shows_what_already_listens() -> None:
    """Nothing serves the public port before Caddy runs."""
    summary = local.summary_from_state(_state(PROXIED_RECORDS[:3], ui=True))
    addresses = [endpoint.address for endpoint in summary.endpoints]
    assert "http://127.0.0.1:16715" in addresses
    assert not any("15715" in address for address in addresses)


def test_before_start_failures_start_no_process(plan: Plan) -> None:
    from qdash.runtime.supervisor import Supervisor

    def refuse() -> None:
        raise StartupError("refused")

    spec = ServiceSpec(
        name="Never",
        argv=["/nonexistent"],
        env={},
        log_name="never.log",
        ready=lambda: True,
        before_start=refuse,
    )
    supervisor = Supervisor(plan.layout, [spec], _reporter()[1], threading.Event())
    with pytest.raises(StartupError, match="refused"):
        supervisor.start()
    assert supervisor.records() == []
    assert not (plan.layout.logs_dir / "never.log").exists()


def test_an_unknown_home_in_caddy_path_ends_the_start_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepared: list[str | None]
) -> None:
    monkeypatch.setattr(local, "prepare_proxy", local_caddy.prepare_proxy)
    stream = io.StringIO()
    status = local.run_local_server(
        ServerOptions(ui=False),
        LocalOptions(home=tmp_path / "home", caddy_path="~no-such-account-qdash/caddy"),
        console.make_console(stream, colour=False),
        stop_event=threading.Event(),
    )
    assert status == 1
    assert "--caddy-path ~no-such-account-qdash/caddy" in stream.getvalue()
    assert prepared == []


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("localhost", "localhost"),
        ("0.0.0.0", "127.0.0.1"),  # noqa: S104 - never bound here
        ("192.0.2.5", "192.0.2.5"),
        ("::1", "[::1]"),
    ],
)
@pytest.mark.parametrize("proxy", [True, False])
def test_links_use_the_host_the_services_table_shows(
    plan: Plan, host: str, expected: str, proxy: bool
) -> None:
    """The sign-in cookie of 127.0.0.1 is not sent to localhost, so the hosts must match."""
    if not proxy:
        plan = replace(plan, proxy=None)
    steps = _steps(plan, ServerOptions(host=host))
    api = steps[PROXIED_API_SERVICE if proxy else "QDash API/UI"]
    shown = steps[CADDY_SERVICE].address if proxy else api.address
    settings = settings_from(api.env)
    assert settings.public_url == shown == f"http://{expected}:15715"
    if proxy:
        assert settings.prefect_public_url == f"{shown}/prefect"


def test_links_follow_an_explicit_client_url_or_ui_port(
    plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    def public_url() -> str:
        return settings_from(_steps(plan)[PROXIED_API_SERVICE].env).public_url

    monkeypatch.setenv("UI_PORT", "15715")
    assert public_url() == "http://127.0.0.1:15715", "the port this instance shows"
    monkeypatch.setenv("UI_PORT", "8080")
    assert public_url() == "http://localhost:8080", "another server's port keeps its default"
    monkeypatch.setenv("CLIENT_URL", "https://qdash.example")
    settings = settings_from(_steps(plan)[PROXIED_API_SERVICE].env)
    assert settings.public_url == "https://qdash.example"
    assert settings.prefect_public_url == "https://qdash.example/prefect"


def test_caddy_listens_on_qdash_port_and_links_follow_it(
    plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Compose .env with QDASH_PORT and the legacy UI_PORT serves one port natively."""
    environ = {"QDASH_PORT": "15800", "API_PORT": "15715", "UI_PORT": "8080"}
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    ports = local_ports.resolve_ports(ServerOptions(), LocalOptions(), environ)
    assert ports.api == 15800
    steps = _steps(replace(plan, ports=replace(PORTS, api=ports.api)))
    assert steps[CADDY_SERVICE].env["QDASH_LISTEN_ADDR"] == ":15800"
    api = steps[PROXIED_API_SERVICE].env
    assert api["QDASH_PORT"] == api["UI_PORT"] == "15800"
    assert settings_from(api).public_url == "http://127.0.0.1:15800"


def test_the_port_option_prepares_an_instance_despite_an_invalid_qdash_port(
    tmp_path: Path, prepared: list[str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QDASH_PORT", "invalid")
    server = ServerOptions(ui=False, port=7777)
    options = LocalOptions()
    ports = local_ports.resolve_ports(server, options)
    assert local.explicit_ports(server, options) == {"api"}
    layout = InstanceLayout(tmp_path / "home")
    plan = local.prepare(server, options, layout, ports, _reporter()[1])
    assert prepared == [None]
    steps = _steps(plan, server)
    assert steps[CADDY_SERVICE].env["QDASH_LISTEN_ADDR"] == ":7777"
    assert settings_from(steps[PROXIED_API_SERVICE].env).public_port == 7777
