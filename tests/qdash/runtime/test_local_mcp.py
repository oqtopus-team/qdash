"""The managed ``qdash-mcp`` of ``qdash server start``: upstream, environment, and summary."""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.capabilities import resolve_runtime_capabilities
from qdash.runtime import console, version
from qdash.runtime.binaries import mcp, mongod
from qdash.runtime.instance import InstanceLayout, InstanceState
from qdash.runtime.local import mcp as local_mcp
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import ports as local_ports
from qdash.runtime.local import runner as local
from qdash.runtime.local.caddy import CADDY_SERVICE, PROXIED_API_SERVICE, ProxyPlan
from qdash.runtime.local.mcp import MCP_SERVICE, InvalidMcpUrlError, McpPlan
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.processes import ProcessRecord
from qdash.runtime.server import ServerOptions

if TYPE_CHECKING:
    from collections.abc import Callable

PASSWORD = "not-a-real-password"  # noqa: S105 - a test value
PORTS = Ports(api=15715, prefect=14200, mongo=17018, api_internal=16715, mcp_internal=18003)
MCP = McpPlan(Path("/opt/qdash-mcp"), "1.12.0")
AGENT_URL = "http://127.0.0.1:8002"
INHERITED = (
    "QDASH_PORT", "API_PORT", "UI_PORT", "CLIENT_URL", "QDASH_MCP_URL", "PI_AGENT_RUNTIME_URL",
    "QDASH_MCP_PATH", "QDASH_MCP_VERSION", "QDASH_MCP_READ_ONLY", "QDASH_MCP_CODE_MODE",
    "QDASH_MCP_FEEDBACK", "QDASH_MCP_TELEMETRY", "QDASH_BASE_URL", "QDASH_WEB_URL", "ENV",
)  # fmt: skip


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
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
        mcp=MCP,
    )


def _steps(plan: Plan, options: LocalOptions | None = None) -> dict[str, Any]:
    steps = local_plan.build_steps(plan, ServerOptions(), options or LocalOptions())
    return {step.name: step for step in steps}


def _without_mcp(plan: Plan) -> Plan:
    return replace(plan, mcp=None, ports=replace(PORTS, mcp_internal=None))


def test_qdash_mcp_runs_on_loopback_before_caddy(
    plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str] = []

    def http_ready(url: str) -> Callable[[], bool]:
        checked.append(url)
        return lambda: True

    monkeypatch.setattr(local_plan, "http_ready", http_ready)
    steps = _steps(plan)
    names = list(steps)
    assert names.index(PROXIED_API_SERVICE) < names.index(MCP_SERVICE) < names.index(CADDY_SERVICE)
    service = steps[MCP_SERVICE]
    assert service.argv == ["/opt/qdash-mcp", "serve", "--host", "127.0.0.1", "--port", "18003"]
    assert service.address == "http://127.0.0.1:18003"
    assert service.log_name == "mcp.log"
    assert "http://127.0.0.1:18003/health" in checked
    assert steps[CADDY_SERVICE].env["QDASH_AGENT_RUNTIME_UPSTREAM"] == "127.0.0.1:18003"


def test_qdash_mcp_calls_this_instance_only(plan: Plan, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_BASE_URL", "https://other.example/api")
    monkeypatch.setenv("QDASH_WEB_URL", "https://other.example")
    monkeypatch.setenv("QDASH_MCP_READ_ONLY", "1")
    monkeypatch.setenv("QDASH_MCP_CODE_MODE", "0")
    monkeypatch.setenv("ENV", "lab-01")
    monkeypatch.setenv("QDASH_MCP_FEEDBACK", "false")
    monkeypatch.setenv("QDASH_MCP_TELEMETRY", "0")
    steps = _steps(plan)
    env = steps[MCP_SERVICE].env
    assert env["QDASH_BASE_URL"] == "http://127.0.0.1:16715/api"
    assert env["QDASH_WEB_URL"] == "http://127.0.0.1:15715"
    assert (env["QDASH_MCP_READ_ONLY"], env["QDASH_MCP_CODE_MODE"]) == ("1", "0")
    assert env["ENV"] == "lab-01"
    assert env["QDASH_MCP_FEEDBACK"] == "false"
    assert env["QDASH_MCP_TELEMETRY"] == "0"
    assert not [value for value in env.values() if PASSWORD in value], "no MongoDB credentials"

    monkeypatch.setenv("CLIENT_URL", "https://qdash.example")
    assert _steps(plan)[MCP_SERVICE].env["QDASH_WEB_URL"] == "https://qdash.example"


def test_the_api_reports_the_managed_mcp(plan: Plan) -> None:
    def available(steps: dict[str, Any]) -> bool:
        env = steps[PROXIED_API_SERVICE].env
        return resolve_runtime_capabilities(env).mcp.available

    assert available(_steps(plan))
    without = _steps(_without_mcp(plan))
    assert MCP_SERVICE not in without
    assert not available(without)


def test_without_an_mcp_server_requests_never_leave_the_instance(plan: Plan) -> None:
    env = _steps(_without_mcp(plan))[CADDY_SERVICE].env
    assert env["QDASH_AGENT_RUNTIME_UPSTREAM"] == env["QDASH_API_UPSTREAM"]


def test_caddy_proxies_an_external_server(plan: Plan, monkeypatch: pytest.MonkeyPatch) -> None:
    def upstream(options: LocalOptions | None = None) -> str:
        steps = _steps(_without_mcp(plan), options)
        return str(steps[CADDY_SERVICE].env["QDASH_AGENT_RUNTIME_UPSTREAM"])

    monkeypatch.setenv("PI_AGENT_RUNTIME_URL", AGENT_URL)
    assert upstream() == AGENT_URL
    monkeypatch.setenv("QDASH_MCP_URL", "https://mcp.example/mcp")
    assert upstream() == "https://mcp.example:443"
    assert upstream(LocalOptions(ephemeral=True, demo=True)) == "127.0.0.1:16715"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:8003", "http://127.0.0.1:8003"),
        (" http://127.0.0.1:8003/ ", "http://127.0.0.1:8003"),
        ("http://mcp.example/mcp/", "http://mcp.example:80"),
        ("https://mcp.example/mcp", "https://mcp.example:443"),
        ("http://[::1]:8003", "http://[::1]:8003"),
        ("http://[::1]/mcp", "http://[::1]:80"),
    ],
)
def test_external_mcp_upstream(url: str, expected: str) -> None:
    assert local_mcp.external_mcp_upstream({"QDASH_MCP_URL": url}) == expected


@pytest.mark.parametrize(
    "url",
    [
        "127.0.0.1:8003",
        "ftp://s3cret.example",
        "http://",
        "http://user:s3cret@mcp.example",
        "http://mcp.example/s3cret",
        "http://mcp.example/mcp?token=s3cret",
        "http://mcp.example:s3cret",
        "http://mcp.example:99999",
        "http://mcp.example:0",
        "https://mcp.example:0/mcp",
        "http://{env.s3cret}:80",
        "http://a b s3cret:80",
        "http://[::1:80",
    ],
)
@pytest.mark.parametrize("name", ["QDASH_MCP_URL", "PI_AGENT_RUNTIME_URL"])
def test_an_address_caddy_cannot_use_is_refused_without_repeating_it(name: str, url: str) -> None:
    with pytest.raises(InvalidMcpUrlError, match=f"^{name} ") as exc:
        local_mcp.external_mcp_upstream({name: url})
    assert "s3cret" not in str(exc.value)


@pytest.mark.parametrize(
    ("environ", "options", "managed"),
    [
        ({}, LocalOptions(), True),
        ({"QDASH_MCP_URL": " "}, LocalOptions(), True),
        ({}, LocalOptions(mcp=False), False),
        ({}, LocalOptions(proxy=False), False),
        ({"QDASH_MCP_URL": AGENT_URL}, LocalOptions(), False),
        ({"PI_AGENT_RUNTIME_URL": AGENT_URL}, LocalOptions(), False),
        ({"PI_AGENT_RUNTIME_URL": AGENT_URL}, LocalOptions(ephemeral=True, demo=True), True),
        ({"QDASH_MCP_URL": AGENT_URL}, LocalOptions(ephemeral=True, demo=True), True),
    ],
)
def test_only_a_managed_mcp_gets_a_port(
    environ: dict[str, str], options: LocalOptions, managed: bool
) -> None:
    ports = local_ports.resolve_ports(ServerOptions(), options, environ)
    assert (ports.mcp_internal is not None) is managed
    assert ("mcp_internal" in ports.by_name()) is managed


def test_picked_ports_of_a_persistent_instance_never_collide() -> None:
    def resolve(options: LocalOptions, picks: list[int]) -> Ports:
        return local_ports.resolve_ports(ServerOptions(), options, {}, pick=iter(picks).__next__)

    picks = [5714, 4200, 27018, 6000, 6000, 7000]
    ports = resolve(LocalOptions(), picks)
    assert (ports.api_internal, ports.mcp_internal) == (6000, 7000)
    explicit = resolve(LocalOptions(mcp_port=6000), picks)
    assert (explicit.api_internal, explicit.mcp_internal) == (7000, 6000)


@pytest.mark.parametrize("ephemeral", [True, False])
def test_the_mcp_port_option_is_explicit(ephemeral: bool) -> None:
    options = LocalOptions(mcp_port=18003, ephemeral=ephemeral)
    assert local_ports.resolve_ports(ServerOptions(), options, {}).mcp_internal == 18003
    assert "mcp_internal" in local.explicit_ports(ServerOptions(), options, {})


def _reporter() -> tuple[io.StringIO, local.ConsoleReporter]:
    stream = io.StringIO()
    return stream, local.ConsoleReporter(console.make_console(stream, colour=False))


def test_prepare_mcp_runs_the_binary_the_user_names(tmp_path: Path) -> None:
    binary = tmp_path / "qdash-mcp"
    binary.write_text("#!/bin/sh\necho 1.12.0\n", encoding="utf-8")
    binary.chmod(0o755)
    stream, reporter = _reporter()
    prepared = local_mcp.prepare_mcp(str(binary), reporter, cancelled=lambda: False)
    assert prepared == McpPlan(binary.resolve(), "1.12.0")
    assert "qdash-mcp 1.12.0" in stream.getvalue()


@pytest.fixture
def prepare(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., tuple[Plan, str]]:
    """``local.prepare`` with a fake mongod and Caddy; returns the plan and the output."""
    resolved = mongod.ResolvedMongod(tmp_path / "mongod", "cache")
    proxy = ProxyPlan(Path("/opt/caddy"), "2.11.9", Path("/caddy/Caddyfile"))
    monkeypatch.setattr(mongod, "resolve_mongod", lambda *_a, **_k: resolved)
    monkeypatch.setattr(mongod, "mongod_version", lambda _path: (9, 0, 8))
    monkeypatch.setattr(local, "check_ports", lambda _ports: None)
    monkeypatch.setattr(local, "prepare_proxy", lambda *_a, **_k: proxy)

    def run(options: LocalOptions) -> tuple[Plan, str]:
        stream, reporter = _reporter()
        server = ServerOptions(ui=False)
        ports = local_ports.resolve_ports(server, options)
        layout = InstanceLayout(tmp_path / "home")
        return local.prepare(server, options, layout, ports, reporter), stream.getvalue()

    return run


def test_prepare_resolves_qdash_mcp_only_when_it_runs(
    prepare: Callable[..., tuple[Plan, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    requests: list[str | None] = []

    def prepare_mcp(mcp_path: str | None, _reporter: Any, **_kwargs: Any) -> McpPlan:
        requests.append(mcp_path)
        return MCP

    monkeypatch.setattr(local, "prepare_mcp", prepare_mcp)
    assert prepare(LocalOptions(mcp_path="/my/mcp"))[0].mcp == MCP
    assert requests == ["/my/mcp"]
    for options in (LocalOptions(mcp=False), LocalOptions(proxy=False)):
        assert prepare(options)[0].mcp is None
    monkeypatch.setenv("QDASH_MCP_URL", AGENT_URL)
    plan, output = prepare(LocalOptions(mcp_path="/my/mcp"))
    assert plan.mcp is None
    assert "--mcp-path and --mcp-port are not used" in " ".join(output.split())
    assert requests == ["/my/mcp"], "nothing else is resolved or downloaded"


def test_a_source_checkout_starts_without_mcp(
    prepare: Callable[..., tuple[Plan, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(version, "qdash_version", lambda: "0.0.0")
    plan, output = prepare(LocalOptions())
    assert plan.mcp is None
    assert plan.ports.mcp_internal is None
    text = " ".join(output.split())
    assert "without the remote MCP endpoint" in text
    assert "--mcp-path" in text
    with pytest.raises(mcp.UnreleasedVersionError):
        prepare(LocalOptions(mcp_port=18003))
    monkeypatch.setenv("QDASH_MCP_VERSION", "latest")
    with pytest.raises(mcp.McpError, match="QDASH_MCP_VERSION"):
        prepare(LocalOptions())


def test_an_unusable_external_address_ends_the_start_before_any_download(
    prepare: Callable[..., tuple[Plan, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mongod, "resolve_mongod", lambda *_a, **_k: pytest.fail("too late"))
    monkeypatch.setenv("QDASH_MCP_URL", "mcp.example")
    with pytest.raises(InvalidMcpUrlError):
        prepare(LocalOptions())


def test_the_summary_shows_the_public_mcp_address() -> None:
    state = InstanceState(
        mode="local persistent",
        home="/q",
        ephemeral=False,
        started_at=0.0,
        supervisor=ProcessRecord("Supervisor", 1, None),
        services=[
            ProcessRecord("Prefect server", 3, None, "http://127.0.0.1:14200"),
            ProcessRecord(PROXIED_API_SERVICE, 4, None, "http://127.0.0.1:16715"),
            ProcessRecord(MCP_SERVICE, 6, None, "http://127.0.0.1:18003"),
            ProcessRecord(CADDY_SERVICE, 5, None, "http://127.0.0.1:15715"),
        ],
        ui=True,
    )
    rows = [(e.service, e.address, e.pid) for e in local.summary_from_state(state).endpoints]
    assert ("Remote MCP", "http://127.0.0.1:15715/mcp", 6) in rows
    assert not [row for row in rows if "18003" in row[1]]
