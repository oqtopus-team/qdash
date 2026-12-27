"""The managed Agent Runtime of ``qdash server start``: when it runs, its wiring, and ``/mcp``."""

from __future__ import annotations

import io
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.capabilities import resolve_runtime_capabilities
from qdash.runtime import console, version
from qdash.runtime.binaries import agent_runtime, mongod
from qdash.runtime.child_env import PROVIDER_NAMES, PROVIDER_PREFIXES
from qdash.runtime.instance import InstanceLayout, InstanceState, SupervisorError
from qdash.runtime.local import agent_runtime as local_agent_runtime
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import ports as local_ports
from qdash.runtime.local import runner as local
from qdash.runtime.local.agent_runtime import (
    AGENT_RUNTIME_SERVICE,
    AgentRuntimePlan,
    has_llm_provider_config,
    load_or_create_agent_token,
    runs_managed_agent_runtime,
)
from qdash.runtime.local.caddy import CADDY_SERVICE, PROXIED_API_SERVICE, ProxyPlan
from qdash.runtime.local.env import service_env
from qdash.runtime.local.mcp import MCP_SERVICE, McpPlan
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.processes import ProcessRecord
from qdash.runtime.server import ServerOptions
from qdash.runtime.supervisor import ServiceSpec

if TYPE_CHECKING:
    from collections.abc import Callable

PASSWORD = "not-a-real-password"  # noqa: S105 - a test value
KEY = {"OPENAI_API_KEY": "fake-model-key"}
PORTS = Ports(api=15715, prefect=14200, mongo=17018, api_internal=16715, agent_internal=18002)
AGENT = AgentRuntimePlan(Path("/opt/qdash-agent-runtime"), "1.12.0", serves_mcp=True)
MCP = McpPlan(Path("/opt/qdash-mcp"), "1.12.0")
AGENT_URL = "http://127.0.0.1:18002"
EXTERNAL = {"PI_AGENT_RUNTIME_URL": "http://127.0.0.1:8002"}
INHERITED = (
    "QDASH_PORT", "API_PORT", "UI_PORT", "CLIENT_URL", "QDASH_MCP_URL", "QDASH_MCP_PATH",
    "QDASH_MCP_VERSION", "QDASH_CONFIG_DIR", "QDASH_CONFIG_OVERRIDE_DIR",
)  # fmt: skip


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in INHERITED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(version, "qdash_version", lambda: "1.12.0")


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
        agent=AGENT,
    )


def _steps(plan: Plan, options: LocalOptions | None = None) -> dict[str, Any]:
    steps = local_plan.build_steps(plan, ServerOptions(), options or LocalOptions())
    return {step.name: step for step in steps}


@pytest.mark.parametrize(
    ("name", "configured"),
    [
        ("OPENAI_API_KEY", True),
        ("ANTHROPIC_API_KEY", True),
        ("GEMINI_API_KEY", True),
        ("AWS_BEARER_TOKEN_BEDROCK", True),
        ("CLASSIFIER_BASE_URL", True),
        ("CLASSIFIER_API_KEY", True),
        ("OPENAI_COMPATIBLE_BASE_URL_CHAT", True),
        ("OPENAI_COMPATIBLE_API_KEY_LAB", True),
        ("AWS_REGION", False),
        ("QDASH_AGENT_PROFILE", False),
    ],
)
def test_has_llm_provider_config(name: str, configured: bool) -> None:
    assert has_llm_provider_config({name: "x"}) is configured
    assert not has_llm_provider_config({name: " "})


@pytest.mark.parametrize(
    ("environ", "enabled", "path", "runs"),
    [
        ({}, True, None, False),
        (KEY, True, None, True),
        ({}, True, "/a/agent", True),
        ({"QDASH_AGENT_RUNTIME_PATH": "/a/agent"}, True, None, True),
        ({"QDASH_AGENT_RUNTIME_PATH": " "}, True, None, False),
        (KEY, False, None, False),
        (KEY | EXTERNAL, True, None, False),
        (KEY | EXTERNAL, True, "/a/agent", False),
        (KEY | {"PI_AGENT_RUNTIME_URL": " "}, True, None, True),
    ],
)
def test_runs_managed_agent_runtime(
    environ: dict[str, str], enabled: bool, path: str | None, runs: bool
) -> None:
    assert runs_managed_agent_runtime(environ, agent_enabled=enabled, agent_path=path) is runs


@pytest.mark.parametrize(
    ("environ", "options", "agent", "mcp"),
    [
        (KEY, LocalOptions(), True, False),
        (KEY, LocalOptions(agent=False), False, True),
        (KEY, LocalOptions(proxy=False), True, False),
        (KEY, LocalOptions(mcp=False), True, False),
        (KEY | {"QDASH_MCP_URL": "http://127.0.0.1:8003"}, LocalOptions(), True, False),
        (KEY | EXTERNAL, LocalOptions(), False, False),
        (KEY, LocalOptions(ephemeral=True), True, False),
        (KEY, LocalOptions(ephemeral=True, demo=True), False, True),
        (
            {"QDASH_AGENT_RUNTIME_PATH": "/a"},
            LocalOptions(ephemeral=True, demo=True),
            False,
            True,
        ),
        (EXTERNAL, LocalOptions(ephemeral=True, demo=True, agent_path="/a"), True, False),
    ],
)
def test_the_agent_runtime_takes_the_place_of_qdash_mcp(
    environ: dict[str, str], options: LocalOptions, agent: bool, mcp: bool
) -> None:
    ports = local_ports.resolve_ports(ServerOptions(), options, environ)
    assert (ports.agent_internal is not None) is agent
    assert (ports.mcp_internal is not None) is mcp
    assert ("agent_internal" in ports.by_name()) is agent


def test_a_build_without_a_release_keeps_the_qdash_mcp_the_user_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(version, "qdash_version", lambda: "0.0.0")
    environ = KEY | {"QDASH_MCP_PATH": "/m/qdash-mcp"}
    ports = local_ports.resolve_ports(ServerOptions(), LocalOptions(), environ)
    assert ports.agent_internal is None
    assert ports.mcp_internal is not None


def test_the_agent_port_is_explicit_and_never_shared() -> None:
    options = LocalOptions(agent_port=6000)
    picks = iter([6000, 7000])
    ports = local_ports.resolve_ports(ServerOptions(), options, KEY, pick=picks.__next__)
    assert (ports.agent_internal, ports.api_internal) == (6000, 7000)
    assert "agent_internal" in local.explicit_ports(ServerOptions(), options, {})


def test_the_agent_runtime_runs_on_loopback_between_the_api_and_caddy(
    plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str] = []

    def http_ready(url: str) -> Callable[[], bool]:
        checked.append(url)
        return lambda: True

    monkeypatch.setattr(local_plan, "http_ready", http_ready)
    steps = _steps(plan)
    names = list(steps)
    order = [names.index(n) for n in (PROXIED_API_SERVICE, AGENT_RUNTIME_SERVICE, CADDY_SERVICE)]
    assert order == sorted(order)
    assert MCP_SERVICE not in steps
    service = steps[AGENT_RUNTIME_SERVICE]
    assert service.argv == [
        "/opt/qdash-agent-runtime", "--host", "127.0.0.1", "--port", "18002",
    ]  # fmt: skip
    assert service.address == AGENT_URL
    assert service.log_name == "agent-runtime.log"
    assert f"{AGENT_URL}/health" in checked


def test_the_runtime_keeps_its_files_in_the_home_and_calls_this_instance(
    plan: Plan, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QDASH_BASE_URL", "https://other.example/api")
    monkeypatch.setenv("PORT", "80")
    monkeypatch.setenv("AGENT_STATE_DIR", "/elsewhere")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lab").mkdir()
    monkeypatch.setenv("QDASH_CONFIG_DIR", "lab")
    env = _steps(plan)[AGENT_RUNTIME_SERVICE].env
    home = plan.layout.home
    expected = {
        "PORT": "18002",
        "AGENT_RUNTIME_HOST": "127.0.0.1",
        "QDASH_BASE_URL": "http://127.0.0.1:16715/api",
        "QDASH_WEB_URL": "http://127.0.0.1:15715",
        "QDASH_CONFIG_DIR": str(tmp_path / "lab"),
        "QDASH_CONFIG_OVERRIDE_DIR": str(home / "config.d"),
        "AGENT_STATE_DIR": str(home / "data" / "agent-runtime"),
        "PI_CODING_AGENT_DIR": str(home / "run" / "pi-agent"),
        "AGENT_WORK_DIR": str(home / "run" / "agent-workspace"),
        "AGENT_RUNTIME_TOKEN_FILE": str(home / "config" / "agent-runtime.token"),
    }
    assert {name: env[name] for name in expected} == expected
    assert "AGENT_SANDBOX_SOCKET" not in env
    assert "AGENT_EXEC_SOCKET" not in env

    monkeypatch.setenv("CLIENT_URL", "https://qdash.example")
    monkeypatch.setenv("AGENT_SANDBOX_SOCKET", "/run/sandbox.sock")
    env = _steps(plan)[AGENT_RUNTIME_SERVICE].env
    assert env["QDASH_WEB_URL"] == "https://qdash.example"
    assert env["AGENT_SANDBOX_SOCKET"] == "/run/sandbox.sock"


def test_the_runtime_gets_the_model_credentials_and_no_others(
    plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    foreign = (
        "QDASH_ADMIN_PASSWORD", "GITHUB_TOKEN", "GH_TOKEN", "QDASH_TOKEN", "QDASH_API_TOKEN",
        "AGENT_RUNTIME_TOKEN", "MONGODB_URI", "MONGO_INITDB_ROOT_PASSWORD", "POSTGRES_PASSWORD",
        "SLACK_BOT_TOKEN", "UNKNOWN_SECRET",
    )  # fmt: skip
    for name in foreign:
        monkeypatch.setenv(name, "s3cret")
    kept = (
        "HOME", "LC_CTYPE", "https_proxy", "NO_PROXY", "SSL_CERT_FILE",
        "NODE_EXTRA_CA_CERTS", "QDASH_AGENT_PROFILE", "QDASH_MCP_READ_ONLY", "CHAT_TIMEOUT_MS",
        "AGENT_RUNTIME_SHUTDOWN_GRACE_MS", "PI_CACHE_RETENTION", "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "AWS_PROFILE",
        "AZURE_OPENAI_ENDPOINT", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "CLASSIFIER_API_KEY",
        "CF_ACCESS_CLIENT_SECRET",
    )  # fmt: skip
    for name in kept:
        monkeypatch.setenv(name, f"kept-{name}")
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL_CHAT", "http://127.0.0.1:9/v1")
    monkeypatch.delenv("OPENAI_COMPATIBLE_API_KEY_CHAT", raising=False)
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL_LAB", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY_LAB", "lab-key")
    env = _steps(plan)[AGENT_RUNTIME_SERVICE].env
    assert {name: env.get(name) for name in kept} == {name: f"kept-{name}" for name in kept}
    assert set(foreign).isdisjoint(env)
    assert env["PATH"].endswith(os.environ["PATH"])
    assert env["OPENAI_COMPATIBLE_API_KEY_CHAT"] == "openai-compatible", "Pi hides keyless models"
    assert env["OPENAI_COMPATIBLE_API_KEY_LAB"] == "lab-key"
    assert not [name for name, value in env.items() if value == "s3cret" or PASSWORD in value]


def test_the_api_uses_the_managed_runtime(plan: Plan, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_RUNTIME_TOKEN", "of-another-runtime")
    monkeypatch.setenv("AGENT_RUNTIME_TOKEN_FILE", "/elsewhere/token")
    env = _steps(plan)[PROXIED_API_SERVICE].env
    assert env["PI_AGENT_RUNTIME_URL"] == AGENT_URL
    assert env["AGENT_RUNTIME_TOKEN_FILE"] == str(plan.layout.agent_token_file)
    assert "AGENT_RUNTIME_TOKEN" not in env
    assert env["QDASH_MANAGED_AGENT_RUNTIME"] == "true"
    resolved = resolve_runtime_capabilities(env)
    assert resolved.agent_runtime.available
    assert resolved.mcp.available


@pytest.mark.parametrize(
    ("serves_mcp", "url", "upstream", "available"),
    [
        (True, None, "127.0.0.1:18002", True),
        (False, None, "127.0.0.1:16715", False),
        (False, "http://127.0.0.1:8003", "http://127.0.0.1:8003", True),
    ],
    ids=["agent", "no-mcp", "external"],
)
def test_where_caddy_sends_mcp(
    plan: Plan,
    monkeypatch: pytest.MonkeyPatch,
    serves_mcp: bool,
    url: str | None,
    upstream: str,
    available: bool,
) -> None:
    """With --no-mcp, /mcp goes to the API, which answers 404, though the runtime runs."""
    if url is not None:
        monkeypatch.setenv("QDASH_MCP_URL", url)
    steps = _steps(replace(plan, agent=replace(AGENT, serves_mcp=serves_mcp)))
    assert steps[CADDY_SERVICE].env["QDASH_AGENT_RUNTIME_UPSTREAM"] == upstream
    resolved = resolve_runtime_capabilities(steps[PROXIED_API_SERVICE].env)
    assert resolved.agent_runtime.available
    assert resolved.mcp.available is available


def test_without_a_proxy_the_api_still_uses_the_runtime(plan: Plan) -> None:
    ports = replace(PORTS, api_internal=None)
    agent = replace(AGENT, serves_mcp=False)
    steps = _steps(replace(plan, proxy=None, ports=ports, agent=agent), LocalOptions(proxy=False))
    assert steps[AGENT_RUNTIME_SERVICE].env["QDASH_BASE_URL"] == "http://127.0.0.1:15715/api"
    assert steps["QDash API/UI"].env["PI_AGENT_RUNTIME_URL"] == AGENT_URL


PROVIDER_ENVS = (
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "AWS_BEARER_TOKEN_BEDROCK",
    "AZURE_OPENAI_API_KEY", "COPILOT_GITHUB_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS",
    "MISTRAL_API_KEY", "OPENROUTER_API_KEY", "OPENAI_COMPATIBLE_API_KEY_CHAT",
    "CLASSIFIER_API_KEY", "CF_ACCESS_CLIENT_SECRET",
    *sorted(PROVIDER_NAMES), *(f"{prefix}ANYTHING" for prefix in PROVIDER_PREFIXES),
)  # fmt: skip


def test_an_isolated_demo_never_inherits_agent_settings(plan: Plan) -> None:
    given = {
        "OPENAI_API_KEY": "s3cret",
        "AGENT_RUNTIME_TOKEN": "s3cret",
        "AGENT_RUNTIME_HOST": "s3cret",
        "AGENT_SANDBOX_SOCKET": "s3cret",
        "AGENT_EXEC_SOCKET": "s3cret",
        "QDASH_AGENT_RUNTIME_PATH": "s3cret",
        "QDASH_AGENT_RUNTIME_VERSION": "s3cret",
        "QDASH_AGENT_PROFILE": "s3cret",
        "PI_AGENT_RUNTIME_URL": "s3cret",
    } | dict.fromkeys(PROVIDER_ENVS, "s3cret")
    ports = replace(PORTS, agent_internal=None)
    env = service_env(plan.layout, ports, None, given, isolated_demo=True)
    assert not set(given) & set(env)
    assert env["QDASH_MANAGED_AGENT_RUNTIME"] == "false"


def test_the_token_is_private_and_kept(tmp_path: Path) -> None:
    path = tmp_path / "config" / "agent-runtime.token"
    load_or_create_agent_token(path)
    token = path.read_text(encoding="utf-8")
    assert len(token) == 64
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    load_or_create_agent_token(path)
    assert path.read_text(encoding="utf-8") == token
    assert path.stat().st_mode & 0o777 == 0o600
    path.write_text("\n", encoding="utf-8")
    load_or_create_agent_token(path)
    assert path.read_text(encoding="utf-8") not in {"\n", token}


def test_a_linked_token_is_refused_and_its_target_untouched(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("of-someone-else", encoding="utf-8")
    target.chmod(0o644)
    path = tmp_path / "agent-runtime.token"
    path.symlink_to(target)
    with pytest.raises(SupervisorError, match="is a symbolic link") as exc:
        load_or_create_agent_token(path)
    assert "of-someone-else" not in str(exc.value)
    assert path.is_symlink()
    assert target.read_text(encoding="utf-8") == "of-someone-else"
    assert target.stat().st_mode & 0o777 == 0o644
    target.unlink()
    with pytest.raises(SupervisorError, match="is a symbolic link"):
        load_or_create_agent_token(path)
    assert not target.exists(), "nothing is created through a dangling link"


@pytest.mark.parametrize("make", [os.mkdir, os.mkfifo])
def test_a_token_that_is_no_regular_file_is_refused(
    make: Callable[[Path], None], tmp_path: Path
) -> None:
    path = tmp_path / "agent-runtime.token"
    make(path)
    path.chmod(0o755)
    with pytest.raises(SupervisorError, match="is not a regular file"):
        load_or_create_agent_token(path)
    assert path.stat().st_mode & 0o777 == 0o755


@pytest.fixture
def prepare(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., tuple[Plan, str]]:
    """``local.prepare`` with fake binaries; returns the plan and the output."""
    resolved = mongod.ResolvedMongod(tmp_path / "mongod", "cache")
    proxy = ProxyPlan(Path("/opt/caddy"), "2.11.9", Path("/caddy/Caddyfile"))
    monkeypatch.setattr(mongod, "resolve_mongod", lambda *_a, **_k: resolved)
    monkeypatch.setattr(mongod, "mongod_version", lambda _path: (9, 0, 8))
    monkeypatch.setattr(local, "check_ports", lambda _ports: None)
    monkeypatch.setattr(local, "prepare_proxy", lambda *_a, **_k: proxy)
    monkeypatch.setattr(local, "prepare_mcp", lambda *_a, **_k: MCP)

    def run(options: LocalOptions) -> tuple[Plan, str]:
        stream = io.StringIO()
        reporter = local.ConsoleReporter(console.make_console(stream, colour=False))
        server = ServerOptions(ui=False)
        ports = local_ports.resolve_ports(server, options)
        layout = InstanceLayout(tmp_path / "home")
        plan = local.prepare(server, options, layout, ports, reporter)
        return plan, " ".join(stream.getvalue().split())

    return run


@pytest.fixture
def binary(tmp_path: Path) -> str:
    path = tmp_path / "agent"
    path.write_text("#!/bin/sh\necho 1.12.0\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_prepare_resolves_the_runtime_and_writes_its_token(
    prepare: Callable[..., tuple[Plan, str]], binary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, output = prepare(LocalOptions(agent_path=binary, mcp_port=18003))
    assert plan.agent == AgentRuntimePlan(Path(binary), "1.12.0", serves_mcp=True)
    assert plan.mcp is None
    assert "qdash-agent-runtime 1.12.0" in output
    assert "The managed Agent Runtime serves /mcp; --mcp-path and --mcp-port are not used" in output
    token = plan.layout.agent_token_file.read_text(encoding="utf-8")
    assert token not in output

    for options in (LocalOptions(mcp=False), LocalOptions(proxy=False)):
        plan, _output = prepare(replace(options, agent_path=binary))
        assert plan.agent is not None
        assert not plan.agent.serves_mcp
    monkeypatch.setenv("QDASH_MCP_URL", "http://127.0.0.1:8003")
    plan, _output = prepare(LocalOptions(agent_path=binary))
    assert plan.agent is not None
    assert not plan.agent.serves_mcp


def test_prepare_starts_no_runtime_without_a_reason(
    prepare: Callable[..., tuple[Plan, str]], binary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, output = prepare(LocalOptions(agent_port=18002))
    assert (plan.agent, plan.mcp) == (None, MCP)
    assert "--agent-port is not used: set a model credential" in output
    assert not plan.layout.agent_token_file.exists()
    monkeypatch.setenv("OPENAI_API_KEY", "fake-model-key")
    assert prepare(LocalOptions(agent=False))[0].agent is None
    monkeypatch.setenv("PI_AGENT_RUNTIME_URL", "http://127.0.0.1:8002")
    plan, output = prepare(LocalOptions(agent_path=binary))
    assert (plan.agent, plan.mcp) == (None, None)
    assert "PI_AGENT_RUNTIME_URL names the Agent Runtime; --agent-path and" in output


def test_a_source_checkout_starts_without_the_runtime(
    prepare: Callable[..., tuple[Plan, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(version, "qdash_version", lambda: "0.0.0")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-model-key")
    plan, output = prepare(LocalOptions(mcp=False))
    assert plan.agent is None
    assert "Starting without the Agent Runtime (AI features)" in output
    assert "--agent-path" in output
    assert "fake-model-key" not in output
    with pytest.raises(agent_runtime.UnreleasedVersionError):
        prepare(LocalOptions(mcp=False, agent_port=18002))
    monkeypatch.setenv("QDASH_AGENT_RUNTIME_VERSION", "latest")
    with pytest.raises(agent_runtime.AgentRuntimeError, match="QDASH_AGENT_RUNTIME_VERSION"):
        prepare(LocalOptions(mcp=False))


def test_an_ephemeral_source_checkout_only_notes_the_missing_runtime(
    prepare: Callable[..., tuple[Plan, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(version, "qdash_version", lambda: "0.0.0")
    options = LocalOptions(ephemeral=True, mcp=False)
    note = "[..] Optional Agent Runtime is off for this build (use --agent-path to enable it)"
    assert "Agent Runtime" not in prepare(options)[1], "nothing asks for one"
    monkeypatch.setenv("OPENAI_API_KEY", "fake-model-key")
    plan, output = prepare(options)
    assert plan.agent is None
    assert note in output
    assert "[!!]" not in output
    assert "fake-model-key" not in output
    assert "Agent Runtime" not in prepare(replace(options, demo=True))[1], "a demo has no key"
    with pytest.raises(agent_runtime.UnreleasedVersionError):
        prepare(replace(options, agent_port=18002))
    assert note not in prepare(replace(options, ephemeral=False))[1]


def test_dev_reloads_the_caddy_routes_and_keeps_mcp_with_the_runtime(plan: Plan) -> None:
    steps = {
        step.name: step
        for step in local_plan.build_steps(
            plan, ServerOptions(dev=True), LocalOptions(ephemeral=True)
        )
    }
    caddy = steps[CADDY_SERVICE]
    assert isinstance(caddy, ServiceSpec)
    assert caddy.argv[-1] == "--watch"
    assert "127.0.0.1:18002" in caddy.env.values()
    runtime = steps[AGENT_RUNTIME_SERVICE]
    assert isinstance(runtime, ServiceSpec)
    assert runtime.reload_requested is None, "a restart would cut running chats"


def test_a_download_shows_progress_and_leaves_none_running(
    binary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[str] = []
    running: list[str] = []

    class Progress:
        def __init__(self, message: str) -> None:
            self.message = message
            shown.append(message)
            running.append(message)

        def stop(self) -> None:
            running.remove(self.message)

    def resolve(*_args: object, on_download: Callable[[object], None], **_kwargs: object) -> object:
        on_download(agent_runtime.Release("qdash-agent-runtime", "1.12.0", "linux-amd64"))
        assert len(running) == 1
        return agent_runtime.ResolvedAgentRuntime(Path(binary), "download")

    monkeypatch.setattr(console, "startup_progress", lambda _console, message: Progress(message))
    monkeypatch.setattr(agent_runtime, "resolve_agent_runtime", resolve)
    reporter = local.ConsoleReporter(
        console.make_console(io.StringIO(), colour=False), starting=True
    )
    local_agent_runtime.prepare_agent_runtime(None, reporter, cancelled=lambda: False)
    assert [message.split()[0] for message in shown] == ["Resolving", "Downloading"]
    assert running == []


def test_an_isolated_demo_resolves_only_the_binary_of_the_option(
    prepare: Callable[..., tuple[Plan, str]], binary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in PROVIDER_ENVS:
        monkeypatch.setenv(name, "s3cret")
    monkeypatch.setenv("QDASH_AGENT_RUNTIME_PATH", "/missing")
    demo = LocalOptions(ephemeral=True, demo=True)
    assert prepare(demo)[0].agent is None
    prepared = prepare(replace(demo, agent_path=binary))[0]
    assert prepared.agent is not None
    for service, step in _steps(prepared, demo).items():
        assert "s3cret" not in step.env.values(), service
    persistent = _steps(prepared)[AGENT_RUNTIME_SERVICE].env
    assert set(PROVIDER_ENVS) <= set(persistent), "only the demo drops them"


@pytest.mark.parametrize("agent_mcp", [True, False])
def test_the_summary_shows_the_runtime_and_the_mcp_address_it_serves(agent_mcp: bool) -> None:
    state = InstanceState(
        mode="local persistent",
        home="/q",
        ephemeral=False,
        started_at=0.0,
        supervisor=ProcessRecord("Supervisor", 1, None),
        services=[
            ProcessRecord(PROXIED_API_SERVICE, 4, None, "http://127.0.0.1:16715"),
            ProcessRecord(AGENT_RUNTIME_SERVICE, 6, None, AGENT_URL),
            ProcessRecord(CADDY_SERVICE, 5, None, "http://127.0.0.1:15715"),
        ],
        ui=True,
        agent_mcp=agent_mcp,
    )
    state = InstanceState.from_json(state.to_json())
    rows = [(e.service, e.address, e.pid) for e in local.summary_from_state(state).endpoints]
    assert ("Agent Runtime", AGENT_URL, 6) in rows
    assert (("Remote MCP", "http://127.0.0.1:15715/mcp", 6) in rows) is agent_mcp
    stream = io.StringIO()
    console.print_dev_summary(
        console.make_console(stream, colour=False),
        local.summary_from_state(state),
        home="/q",
        login="config/login",
        demo=None,
    )
    assert ("http://127.0.0.1:15715/mcp" in stream.getvalue()) is agent_mcp
    assert AGENT_URL not in stream.getvalue(), "only public addresses"


def test_the_service_name_is_the_one_of_the_port_checks() -> None:
    assert local_ports.PORT_NAMES["agent_internal"] == local_agent_runtime.AGENT_RUNTIME_SERVICE
