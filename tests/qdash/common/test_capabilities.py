"""Which optional features a deployment serves, by the environment of its API."""

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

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
from qdash.runtime import local_env, web
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local import Ports

if TYPE_CHECKING:
    from collections.abc import Iterator

ADDRESS = {"PI_AGENT_RUNTIME_URL": "http://agent-runtime:8002"}
AGENT = {**ADDRESS, "AGENT_RUNTIME_TOKEN": "secret"}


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
    resolved = resolve_runtime_capabilities({**AGENT, "METRIC_RUNNER_SOCKET": str(runner_socket)})

    assert _available(resolved) == dict.fromkeys(RuntimeCapabilities.model_fields, True)
    assert all(feature["reason"] is None for feature in resolved.model_dump().values())
    assert format_unavailable_features(resolved) is None


def test_managed_instance_behind_caddy_serves_prefect_and_mcp(tmp_path: Path) -> None:
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=True, managed_mcp=True))

    assert _available(resolved) == {
        "agent_runtime": False,
        "mcp": True,
        "metric_script_runner": False,
        "prefect_proxy": True,
    }
    assert format_unavailable_features(resolved) == (
        "Agent Runtime, isolated metric script runner (Docker Compose only)"
    )


def test_managed_instance_without_proxy_serves_none(tmp_path: Path) -> None:
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=False))

    assert _available(resolved) == dict.fromkeys(RuntimeCapabilities.model_fields, False)
    assert all(feature["reason"] for feature in resolved.model_dump().values())
    summary = format_unavailable_features(resolved)
    assert summary is not None
    assert summary.endswith(
        "; remote MCP endpoint at /mcp (needs the proxy); Prefect UI at /prefect (needs the proxy)"
    )


def test_a_managed_instance_without_its_mcp_says_why(tmp_path: Path) -> None:
    resolved = resolve_runtime_capabilities(_managed_env(tmp_path, proxy=True))

    assert not resolved.mcp.available
    assert resolved.mcp.reason == capabilities.MCP_DISABLED_REASON
    assert "--no-mcp" in capabilities.MCP_DISABLED_REASON
    summary = format_unavailable_features(resolved)
    assert summary is not None
    assert summary.endswith("; remote MCP endpoint at /mcp (managed qdash-mcp is off)")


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


def test_only_the_missing_features_are_listed() -> None:
    present = FeatureAvailability(available=True)
    missing = FeatureAvailability(available=False, reason="why")
    resolved = RuntimeCapabilities(
        agent_runtime=present, mcp=present, metric_script_runner=missing, prefect_proxy=present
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
