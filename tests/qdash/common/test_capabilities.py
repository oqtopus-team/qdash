"""Which optional features a deployment serves, by the environment of its API."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.metric_runtime.executor import settings as metric_settings
from qdash.common import capabilities
from qdash.common.capabilities import (
    FeatureAvailability,
    RuntimeCapabilities,
    format_unavailable_features,
    resolve_runtime_capabilities,
)
from qdash.common.env_registry import ENV_VARS
from qdash.runtime import web
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local import env as local_env
from qdash.runtime.local.ports import Ports

if TYPE_CHECKING:
    from collections.abc import Iterator

ADDRESS = {"PI_AGENT_RUNTIME_URL": "http://agent-runtime:8002"}
AGENT = {**ADDRESS, "AGENT_RUNTIME_TOKEN": "secret"}
SANDBOX = {"AGENT_SANDBOX_SOCKET": "/run/agent-sandbox/sandbox.sock"}
SANDBOX_SUMMARY = (
    "isolated Agent workspace with shell and file tools (Docker Compose only, or set "
    "AGENT_SANDBOX_SOCKET)"
)


def _available(resolved: RuntimeCapabilities) -> dict[str, bool]:
    return {name: feature["available"] for name, feature in resolved.model_dump().items()}


@pytest.fixture(autouse=True)
def _no_mounted_runner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The default socket directory of the host running the tests must not matter."""
    monkeypatch.setattr(
        capabilities, "DEFAULT_METRIC_RUNNER_SOCKET", str(tmp_path / "absent" / "metric.sock")
    )


@pytest.fixture
def runner_socket() -> Iterator[Path]:
    # Not tmp_path: a Unix socket path has a limit of about 100 characters.
    with (
        tempfile.TemporaryDirectory(dir="/tmp") as directory,
        socket.socket(socket.AF_UNIX) as server,
    ):
        path = Path(directory) / "m.sock"
        server.bind(str(path))
        yield path


def _managed_env(
    tmp_path: Path, *, proxy: bool, managed_mcp: bool = False, **inherited: str
) -> dict[str, str]:
    ports = Ports(api=5715, prefect=4200, mongo=27018)
    return local_env.service_env(
        InstanceLayout(tmp_path), ports, None, inherited, proxy=proxy, managed_mcp=managed_mcp
    )


def test_docker_compose_serves_everything(runner_socket: Path) -> None:
    resolved = resolve_runtime_capabilities(
        {**AGENT, **SANDBOX, "METRIC_RUNNER_SOCKET": str(runner_socket)}
    )

    assert _available(resolved) == dict.fromkeys(RuntimeCapabilities.model_fields, True)
    assert all(feature["reason"] is None for feature in resolved.model_dump().values())
    assert format_unavailable_features(resolved) is None


def test_managed_instance_behind_caddy_serves_prefect_and_mcp(tmp_path: Path) -> None:
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=True, managed_mcp=True))

    assert _available(resolved) == {
        "agent_runtime": False,
        "agent_sandbox": False,
        "mcp": True,
        "metric_script_runner": False,
        "prefect_proxy": True,
    }
    assert format_unavailable_features(resolved) == (
        "Agent Runtime (needs a model credential such as OPENAI_API_KEY, or "
        "PI_AGENT_RUNTIME_URL); "
        "isolated metric script runner (Docker Compose only)"
    )


def test_managed_instance_without_proxy_serves_none(tmp_path: Path) -> None:
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=False))

    assert _available(resolved) == dict.fromkeys(RuntimeCapabilities.model_fields, False)
    assert all(feature["reason"] for feature in resolved.model_dump().values())
    summary = format_unavailable_features(resolved)
    assert summary is not None
    assert summary.endswith(
        "; remote MCP endpoint (/mcp), Prefect UI at /prefect (needs the proxy)"
    )


def test_managed_caddy_serves_mcp_of_an_external_agent_runtime(tmp_path: Path) -> None:
    """Its ``/mcp`` route goes to the Agent Runtime ``PI_AGENT_RUNTIME_URL`` names."""
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=True) | AGENT)

    assert resolved.agent_runtime.available
    assert resolved.mcp.available
    assert resolved.mcp.reason is None


def test_managed_instance_without_proxy_never_serves_mcp(tmp_path: Path) -> None:
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=False) | AGENT)

    assert resolved.agent_runtime.available
    assert not resolved.mcp.available
    assert resolved.mcp.reason == capabilities.MCP_PROXY_REASON
    summary = format_unavailable_features(resolved)
    assert summary is not None
    assert summary.endswith("remote MCP endpoint (/mcp), Prefect UI at /prefect (needs the proxy)")


def test_managed_caddy_cannot_route_mcp_to_an_unusable_url(tmp_path: Path) -> None:
    env = _managed_env(tmp_path, proxy=True) | AGENT | {"PI_AGENT_RUNTIME_URL": "http://h/x"}
    assert not resolve_runtime_capabilities(env).mcp.available
    env = _managed_env(tmp_path, proxy=True, QDASH_MCP_URL="http://h/x")
    assert not resolve_runtime_capabilities(env).mcp.available


def test_compose_proxy_serves_mcp_whatever_the_url() -> None:
    """Only the managed Caddy derives its upstream from the URL; Compose names its own."""
    environ = {**AGENT, "PI_AGENT_RUNTIME_URL": "http://agent-runtime:8002/base"}
    assert resolve_runtime_capabilities(environ).mcp.available


@pytest.mark.parametrize(
    ("url", "upstream"),
    [
        ("http://127.0.0.1:8002", "http://127.0.0.1:8002"),
        ("http://agent-runtime:8002/", "http://agent-runtime:8002"),
        (" HTTPS://Runtime.Example.com ", "https://runtime.example.com:443"),
        ("http://runtime.example.com", "http://runtime.example.com:80"),
        ("http://[::1]:8002", "http://[::1]:8002"),
    ],
)
def test_the_agent_runtime_upstream_follows_the_url(url: str, upstream: str) -> None:
    assert capabilities.agent_runtime_url_problem(url) is None
    assert capabilities.agent_runtime_upstream(url) == upstream


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        ("agent-runtime:8002", "http:// or https://"),
        ("ftp://host:21", "http:// or https://"),
        ("http://", "no host"),
        ("http://:8002", "no host"),
        ("http://host:99999", "not a valid URL"),
        ("http://host:port", "not a valid URL"),
        ("http://user:secret@host:8002", "credentials"),
        ("http://host:8002/runtime", "without a path"),
        ("http://host:8002/?a=1", "without a path"),
        ("http://ho{st}:8002", "invalid host"),
        ("http://[::zz]:8002", "not a valid URL"),
        ("http://host:0", "port 0"),
    ],
)
def test_an_unusable_agent_runtime_url_has_a_problem(url: str, problem: str) -> None:
    found = capabilities.agent_runtime_url_problem(url)
    assert found is not None
    assert problem in found
    assert "secret" not in found
    assert capabilities.agent_runtime_upstream(url) is None


def test_a_blank_url_has_no_upstream() -> None:
    assert capabilities.agent_runtime_upstream("  ") is None


def test_a_managed_instance_without_its_mcp_says_why(tmp_path: Path) -> None:
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=True))

    assert not resolved.mcp.available
    assert resolved.mcp.reason == capabilities.MCP_DISABLED_REASON
    assert "--no-mcp" in capabilities.MCP_DISABLED_REASON
    summary = format_unavailable_features(resolved)
    assert summary is not None
    assert summary.endswith("; remote MCP endpoint (/mcp) (managed qdash-mcp is off)")


@pytest.mark.parametrize(
    "external", [ADDRESS, {"QDASH_MCP_URL": "http://127.0.0.1:8003/mcp"}], ids=["agent", "mcp"]
)
def test_the_managed_caddy_serves_an_external_mcp(tmp_path: Path, external: dict[str, str]) -> None:
    """MCP clients send their own tokens, so the Agent Runtime's credential does not matter."""
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=True) | external)
    assert resolved.mcp.available
    assert not resolved.agent_runtime.available

    direct = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=False) | external)
    assert direct.mcp.reason == capabilities.MCP_PROXY_REASON


@pytest.mark.parametrize(
    ("managed_mcp", "proxy", "reason"),
    [
        (None, "true", None),
        ("true", "true", None),
        ("false", "true", capabilities.MCP_DISABLED_REASON),
        (None, "false", capabilities.MCP_PROXY_REASON),
    ],
    ids=["unset", "serves-mcp", "no-mcp", "no-proxy"],
)
def test_a_managed_agent_runtime_is_available_before_its_token_exists(
    tmp_path: Path, managed_mcp: str | None, proxy: str, reason: str | None
) -> None:
    environ = {
        **ADDRESS,
        "AGENT_RUNTIME_TOKEN_FILE": str(tmp_path / "absent"),
        "QDASH_MANAGED_PROXY": proxy,
        "QDASH_MANAGED_AGENT_RUNTIME": "true",
        **({} if managed_mcp is None else {"QDASH_MANAGED_MCP": managed_mcp}),
    }
    resolved = resolve_runtime_capabilities(environ)
    assert resolved.agent_runtime.available
    assert (resolved.mcp.available, resolved.mcp.reason) == (reason is None, reason)

    external = resolve_runtime_capabilities(environ | {"QDASH_MCP_URL": "http://127.0.0.1:8003"})
    assert external.mcp.available is (proxy == "true")


def test_the_managed_instance_overrides_an_inherited_agent_setting(tmp_path: Path) -> None:
    env = _managed_env(tmp_path, proxy=True, QDASH_MANAGED_AGENT_RUNTIME="true")
    assert not resolve_runtime_capabilities(env).agent_runtime.available


def test_the_managed_instance_overrides_an_inherited_mcp_setting(tmp_path: Path) -> None:
    env = _managed_env(tmp_path, proxy=True, QDASH_MANAGED_MCP="true")
    assert not resolve_runtime_capabilities(env).mcp.available


def test_the_managed_instance_overrides_an_inherited_proxy_setting(tmp_path: Path) -> None:
    env = _managed_env(tmp_path, proxy=False, QDASH_MANAGED_PROXY="true")
    assert not resolve_runtime_capabilities(env).prefect_proxy.available


def test_an_api_that_serves_the_ui_itself_has_no_proxy() -> None:
    """``qdash server start --external`` with a built UI answers /prefect and /mcp with 503."""
    resolved = resolve_runtime_capabilities({**AGENT, "QDASH_UI_DIR": "/srv/ui"})

    assert resolved.agent_runtime.available
    assert not resolved.prefect_proxy.available
    assert not resolved.mcp.available


@pytest.mark.parametrize("url", ["", "  "])
def test_a_blank_agent_url_counts_as_unset(url: str) -> None:
    resolved = resolve_runtime_capabilities({"PI_AGENT_RUNTIME_URL": url})
    assert not resolved.agent_runtime.available
    assert resolved.mcp.reason == capabilities.MCP_AGENT_REASON


def _token_file(tmp_path: Path, content: bytes | None) -> dict[str, str]:
    """The variables of an API whose token file holds ``content``; None writes no file."""
    path = tmp_path / "token"
    if content is not None:
        path.write_bytes(content)
    return {**ADDRESS, "AGENT_RUNTIME_TOKEN": "", "AGENT_RUNTIME_TOKEN_FILE": str(path)}


@pytest.mark.parametrize(
    ("content", "available"),
    [(b"secret\n", True), (b"", False), (b" \n", False), (b"\xff\xfe", False), (None, False)],
)
@pytest.mark.parametrize("token", ["", "  ", "\t\n"])
def test_the_agent_needs_a_readable_credential(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    token: str,
    content: bytes | None,
    available: bool,
) -> None:
    from qdash.api.services.agent.pi_chat import runtime_headers

    environ = _token_file(tmp_path, content) | {"AGENT_RUNTIME_TOKEN": token}
    resolved = resolve_runtime_capabilities(environ)
    assert resolved.agent_runtime.available is available
    assert resolved.mcp.available is available
    if not available:
        assert resolved.agent_runtime.reason == capabilities.AGENT_CREDENTIAL_REASON
        assert resolved.mcp.reason == capabilities.MCP_AGENT_REASON

    # The same answer as the API gets when it builds a request.
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    if available:
        assert runtime_headers() == {"Authorization": "Bearer secret"}
    else:
        with pytest.raises((RuntimeError, OSError, ValueError)):
            runtime_headers()


@pytest.mark.parametrize(
    "credential",
    [
        {},
        {"AGENT_RUNTIME_TOKEN": "", "AGENT_RUNTIME_TOKEN_FILE": ""},
        {"AGENT_RUNTIME_TOKEN": "  "},
        {"AGENT_RUNTIME_TOKEN_FILE": "/" + "x" * 2048},
        {"AGENT_RUNTIME_TOKEN_FILE": "/run/\0token"},
        {"AGENT_RUNTIME_TOKEN_FILE": "/"},
    ],
)
def test_an_unusable_credential_turns_the_agent_off(credential: dict[str, str]) -> None:
    assert not resolve_runtime_capabilities({**ADDRESS, **credential}).agent_runtime.available


def test_the_token_wins_over_its_file(tmp_path: Path) -> None:
    environ = _token_file(tmp_path, None) | {"AGENT_RUNTIME_TOKEN": "secret"}
    assert resolve_runtime_capabilities(environ).agent_runtime.available


@pytest.mark.parametrize(
    ("sockets", "available"),
    [
        ({}, False),
        (SANDBOX, True),
        ({"AGENT_SANDBOX_SOCKET": ""}, False),
        ({"AGENT_SANDBOX_SOCKET": "  "}, False),
        ({"AGENT_EXEC_SOCKET": "/run/agent-exec/exec.sock"}, True),
        ({"AGENT_EXEC_SOCKET": ""}, False),
        # An empty current name turns the workspace off; the legacy one does not bring it back.
        ({"AGENT_SANDBOX_SOCKET": "", "AGENT_EXEC_SOCKET": "/run/exec.sock"}, False),
        ({**SANDBOX, "AGENT_EXEC_SOCKET": ""}, True),
    ],
)
def test_the_agent_sandbox_follows_the_socket_of_the_agent_runtime(
    sockets: dict[str, str], available: bool
) -> None:
    """The same names and precedence as ``agent-runtime/test/sandbox-protocol.test.mjs``."""
    resolved = resolve_runtime_capabilities({**AGENT, **sockets})
    assert resolved.agent_sandbox.available is available
    assert resolved.agent_sandbox.reason == (
        None if available else capabilities.AGENT_SANDBOX_REASON
    )
    summary = format_unavailable_features(resolved)
    assert summary is not None
    assert (SANDBOX_SUMMARY in summary) is not available


def test_the_agent_sandbox_needs_the_agent_runtime() -> None:
    resolved = resolve_runtime_capabilities(SANDBOX)
    assert not resolved.agent_sandbox.available
    assert resolved.agent_sandbox.reason == capabilities.AGENT_SANDBOX_AGENT_REASON
    summary = format_unavailable_features(resolved)
    assert summary is not None
    assert "workspace" not in summary


def test_proxy_enabled_wins_over_the_environment() -> None:
    assert resolve_runtime_capabilities(AGENT, proxy_enabled=True).mcp.available
    without = resolve_runtime_capabilities(AGENT, proxy_enabled=False)
    assert not without.mcp.available
    assert not without.prefect_proxy.available


@pytest.mark.parametrize(
    ("environ", "available"),
    [
        ({"METRIC_RUNNER_MODE": "local"}, True),
        ({"METRIC_RUNNER_MODE": " Local "}, True),
        ({"METRIC_RUNNER_MODE": "socket"}, False),
        # Not a mode: the metric runtime falls back to the socket.
        ({"METRIC_RUNNER_MODE": "subprocess"}, False),
        ({"METRIC_RUNNER_SOCKET": "/nonexistent/metric.sock"}, False),
        ({"METRIC_RUNNER_SOCKET": "/tmp/" + "x" * 2048}, False),
        ({"METRIC_RUNNER_SOCKET": "/tmp/\0metric.sock"}, False),
        ({}, False),
    ],
)
def test_metric_script_runner_without_a_socket(environ: dict[str, str], available: bool) -> None:
    assert resolve_runtime_capabilities(environ).metric_script_runner.available is available


def test_a_plain_file_is_not_a_runner_socket(tmp_path: Path) -> None:
    path = tmp_path / "metric.sock"
    path.touch()
    resolved = resolve_runtime_capabilities({"METRIC_RUNNER_SOCKET": str(path)})
    assert not resolved.metric_script_runner.available


@pytest.mark.parametrize("error", [OSError("name too long"), RuntimeError("symlink loop")])
def test_a_socket_that_cannot_be_examined_is_missing(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Whatever the Python version raises; some already turn these errors into False."""

    def fail(_self: Path) -> bool:
        raise error

    monkeypatch.setattr(Path, "is_socket", fail)
    monkeypatch.setattr(Path, "is_dir", fail)
    for environ in ({"METRIC_RUNNER_SOCKET": "/srv/metric.sock"}, {}):
        assert not resolve_runtime_capabilities(environ).metric_script_runner.available


def test_a_restarting_runner_stays_available_on_its_mounted_volume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(capabilities, "DEFAULT_METRIC_RUNNER_SOCKET", str(tmp_path / "metric.sock"))
    assert resolve_runtime_capabilities({}).metric_script_runner.available


def test_the_process_environment_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PI_AGENT_RUNTIME_URL", "http://127.0.0.1:8002")
    monkeypatch.setenv("AGENT_RUNTIME_TOKEN", "secret")
    assert resolve_runtime_capabilities().agent_runtime.available
    monkeypatch.delenv("PI_AGENT_RUNTIME_URL")
    assert not resolve_runtime_capabilities().agent_runtime.available


def test_the_summary_names_the_credential_when_only_that_is_missing() -> None:
    summary = format_unavailable_features(resolve_runtime_capabilities(ADDRESS))
    assert summary is not None
    assert summary.startswith(
        "Agent Runtime (needs AGENT_RUNTIME_TOKEN or AGENT_RUNTIME_TOKEN_FILE); "
    )
    assert summary.endswith("; remote MCP endpoint (/mcp) (needs an Agent Runtime)")


def test_only_the_missing_features_are_listed() -> None:
    present = FeatureAvailability(available=True)
    missing = FeatureAvailability(available=False, reason="why")
    resolved = RuntimeCapabilities(
        agent_runtime=present,
        agent_sandbox=present,
        mcp=present,
        metric_script_runner=missing,
        prefect_proxy=present,
    )
    assert format_unavailable_features(resolved) == (
        "isolated metric script runner (Docker Compose only)"
    )


@pytest.mark.parametrize("mode", ["", "local", " LOCAL ", "socket", "bogus"])
def test_the_metric_runner_mode_matches_the_metric_runtime(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("METRIC_RUNNER_MODE", mode)
    monkeypatch.setenv("METRIC_RUNNER_SOCKET", "/nonexistent/metric.sock")
    runs_locally = metric_settings.load_settings().mode == "local"
    assert resolve_runtime_capabilities().metric_script_runner.available is runs_locally


def test_copied_names_match_their_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    assert capabilities.DEFAULT_METRIC_RUNNER_SOCKET == metric_settings.DEFAULT_SOCKET_PATH
    assert capabilities.UI_DIR_ENV == web.UI_DIR_ENV
    assert capabilities.MANAGED_PROXY_ENV == local_env.MANAGED_PROXY_ENV
    assert capabilities.MANAGED_MCP_ENV == local_env.MANAGED_MCP_ENV
    for name in (
        capabilities.AGENT_RUNTIME_URL_ENV,
        capabilities.AGENT_RUNTIME_TOKEN_ENV,
        capabilities.AGENT_RUNTIME_TOKEN_FILE_ENV,
        capabilities.AGENT_SANDBOX_SOCKET_ENV,
        capabilities.AGENT_EXEC_SOCKET_ENV,
        capabilities.MANAGED_MCP_ENV,
        capabilities.MANAGED_PROXY_ENV,
        capabilities.MCP_URL_ENV,
        capabilities.METRIC_RUNNER_MODE_ENV,
        capabilities.METRIC_RUNNER_SOCKET_ENV,
        capabilities.UI_DIR_ENV,
    ):
        assert name in ENV_VARS
    assert ENV_VARS["METRIC_RUNNER_SOCKET"].default == metric_settings.DEFAULT_SOCKET_PATH
    assert ENV_VARS["METRIC_RUNNER_MODE"].default == metric_settings.DEFAULT_RUNNER_MODE


def test_the_module_imports_no_server_code() -> None:
    probe = (
        "import sys, qdash.common.capabilities\n"
        "print([m for m in ('fastapi', 'pymongo', 'qdash.api', 'qdash.dbmodel')"
        " if m in sys.modules])"
    )
    result = subprocess.run(  # noqa: S603 - this interpreter with a fixed probe
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_the_token_file_is_read_like_the_api_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.api.services.agent.pi_chat import runtime_headers

    home = tmp_path / "home"
    home.mkdir()
    (home / "token").write_text("secret\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AGENT_RUNTIME_TOKEN", raising=False)
    monkeypatch.setenv("AGENT_RUNTIME_TOKEN_FILE", " ~/token ")
    environ = {**ADDRESS, "AGENT_RUNTIME_TOKEN_FILE": " ~/token "}
    assert resolve_runtime_capabilities(environ).agent_runtime.available
    assert runtime_headers() == {"Authorization": "Bearer secret"}

    # A relative path is read against the current directory, by both.
    monkeypatch.chdir(home)
    monkeypatch.setenv("AGENT_RUNTIME_TOKEN_FILE", "token")
    relative = {**ADDRESS, "AGENT_RUNTIME_TOKEN_FILE": "token"}
    assert resolve_runtime_capabilities(relative).agent_runtime.available
    assert runtime_headers() == {"Authorization": "Bearer secret"}


@pytest.mark.parametrize(
    ("make", "kind", "reason"),
    [
        (lambda path: None, capabilities.CREDENTIAL_FILE_MISSING, "names no file"),
        (lambda path: path.mkdir(), capabilities.CREDENTIAL_FILE_UNUSABLE, "not a regular file"),
        (lambda path: path.write_text(" \n\t"), capabilities.CREDENTIAL_FILE_UNUSABLE, "is empty"),
        (
            lambda path: path.write_bytes(b"\xff\xfe"),
            capabilities.CREDENTIAL_FILE_UNUSABLE,
            "as text",
        ),
    ],
)
def test_token_file_problems_are_named_without_raising(
    tmp_path: Path, make: Any, kind: str, reason: str
) -> None:
    path = tmp_path / "token"
    make(path)
    problem = capabilities.agent_token_file_problem(str(path))
    assert problem is not None
    assert problem[0] == kind
    assert reason in problem[1]
    environ = {**ADDRESS, "AGENT_RUNTIME_TOKEN_FILE": str(path)}
    assert not resolve_runtime_capabilities(environ).agent_runtime.available


def test_a_token_file_of_an_unknown_user_is_unusable() -> None:
    value = "~qdash-no-such-user-xyz/token"
    assert capabilities.agent_token_file_problem(value) == (
        capabilities.CREDENTIAL_FILE_UNUSABLE,
        "names the home directory of an unknown user",
    )
    environ = {**ADDRESS, "AGENT_RUNTIME_TOKEN_FILE": value}
    assert not resolve_runtime_capabilities(environ).agent_runtime.available


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads anything")
def test_an_unreadable_token_file_is_unusable(tmp_path: Path) -> None:
    path = tmp_path / "token"
    path.write_text("secret", encoding="utf-8")
    path.chmod(0)
    try:
        problem = capabilities.agent_token_file_problem(str(path))
    finally:
        path.chmod(0o600)
    assert problem == (capabilities.CREDENTIAL_FILE_UNUSABLE, "cannot be read")


def _loop(path: Path) -> None:
    path.symlink_to(path)


def _under_a_file(path: Path) -> Path:
    path.write_text("secret", encoding="utf-8")
    return path / "token"


def test_a_link_loop_or_a_file_parent_is_unusable_not_missing(tmp_path: Path) -> None:
    """``Path.exists()`` is False for both, which a container would accept as not yet created."""
    loop = tmp_path / "loop"
    _loop(loop)
    nested = _under_a_file(tmp_path / "file")
    for value, reason in ((loop, "cannot be examined"), (nested, "not a directory")):
        problem = capabilities.agent_token_file_problem(str(value))
        assert problem is not None
        assert problem[0] == capabilities.CREDENTIAL_FILE_UNUSABLE
        assert reason in problem[1]


def test_a_link_to_a_file_not_created_yet_is_missing(tmp_path: Path) -> None:
    link = tmp_path / "token"
    link.symlink_to(tmp_path / "later")
    problem = capabilities.agent_token_file_problem(str(link))
    assert problem is not None
    assert problem[0] == capabilities.CREDENTIAL_FILE_MISSING
    (tmp_path / "later").write_text("secret", encoding="utf-8")
    assert capabilities.agent_token_file_problem(str(link)) is None
