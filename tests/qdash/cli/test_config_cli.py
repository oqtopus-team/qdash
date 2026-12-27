"""``qdash server config view`` and ``qdash server config validate``."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from qdash.cli import main as cli
from qdash.cli.config import run_validate, run_view
from qdash.common.env_registry import REDACTED
from qdash.plugin_sdk import resolve_plugin_data_dir
from qdash.runtime import version
from qdash.runtime.config_view import ConfigOptions
from qdash.runtime.instance import InstanceLayout

SECRETS = ("hunter2-secret", "prefect-secret", "client-secret", "stored-secret", "gh-secret")


@pytest.fixture(autouse=True)
def _released(monkeypatch: pytest.MonkeyPatch) -> None:
    """The features of an instance depend on whether its QDash is a release."""
    monkeypatch.setattr(version, "qdash_version", lambda: "1.12.0")


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        "XDG_DATA_HOME": str(tmp_path / "xdg-data"),
        **extra,
    }


def _view(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    environ: dict[str, str],
    options: ConfigOptions | None = None,
    *,
    show_sources: bool = False,
) -> dict[str, Any]:
    status = run_view(
        options or ConfigOptions(),
        show_sources=show_sources,
        as_json=True,
        environ=environ,
        cwd=tmp_path,
    )
    assert status == 0
    return json.loads(capsys.readouterr().out)


def _validate(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    environ: dict[str, str],
    options: ConfigOptions | None = None,
    *,
    container: bool = False,
) -> tuple[int, dict[str, Any]]:
    status = run_validate(
        options or ConfigOptions(),
        as_json=True,
        environ=environ,
        cwd=tmp_path,
        container=container,
    )
    return status, json.loads(capsys.readouterr().out)


def _codes(report: dict[str, Any], key: str) -> list[str]:
    return [finding["code"] for finding in report[key]]


def test_managed_view_shows_the_instance_layout(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions(home="home"))
    layout = InstanceLayout((tmp_path / "home").resolve())

    assert view["mode"] == "managed"
    assert view["home"] == str(layout.home)
    assert view["paths"]["config_override_dir"] == str(layout.config_override_dir)
    assert view["paths"]["log_dir"] == str(layout.logs_dir)
    assert view["paths"]["calib_data_dir"] == str(layout.calib_dir)
    assert view["paths"]["qubex_config_path"] == str(layout.config_tree_dir)
    assert view["paths"]["config_path"] == str(layout.config_tree_dir)
    assert view["mongo"]["host"] == "127.0.0.1"
    assert view["mongo"]["port"] == 27018
    assert view["prefect"]["api_url"] == "http://127.0.0.1:4200/api"
    assert view["public"] == {
        "public_url": "http://127.0.0.1:5714",
        "prefect_public_url": "http://127.0.0.1:5714/prefect",
    }
    assert view["ports"] == {"api_port": 5714, "public_port": 5714, "ui_port": 5714}
    assert view["worker"]["resource_defaults"]["QDASH_MONGO_MAX_POOL_SIZE"] == "10"
    assert not layout.home.exists(), "view must not create the home"


def test_no_proxy_shows_the_prefect_server_itself(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions(home="home", proxy=False))
    assert view["public"] == {
        "public_url": "http://127.0.0.1:5714",
        "prefect_public_url": "http://127.0.0.1:4200",
    }
    assert view["ports"] == {"api_port": 5714, "public_port": 5714, "ui_port": 5714}


def test_view_shows_the_features_the_api_would_report(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def capabilities(options: ConfigOptions, **extra: str) -> dict[str, Any]:
        environ = _env(tmp_path, METRIC_RUNNER_SOCKET=str(tmp_path / "none.sock"), **extra)
        return _view(capsys, tmp_path, environ, options)["capabilities"]

    def names(section: dict[str, Any]) -> set[str]:
        return {name for name, feature in section.items() if feature["available"]}

    proxied = capabilities(ConfigOptions(home="home"))
    assert names(proxied) == {"mcp", "prefect_proxy"}
    assert proxied["mcp"] == {"available": True, "reason": None}
    assert proxied["prefect_proxy"] == {"available": True, "reason": None}
    assert "OPENAI_API_KEY" in proxied["agent_runtime"]["reason"]
    direct = capabilities(ConfigOptions(home="home", proxy=False))
    assert names(direct) == set()
    assert "without its proxy" in direct["mcp"]["reason"]
    no_mcp = ConfigOptions(home="home", mcp=False)
    without = capabilities(no_mcp)
    assert names(without) == {"prefect_proxy"}
    assert "--no-mcp" in without["mcp"]["reason"]
    for name in ("QDASH_MCP_URL", "PI_AGENT_RUNTIME_URL"):
        external = {name: "http://127.0.0.1:8003"}
        assert capabilities(no_mcp, **external)["mcp"]["available"], name
        assert not capabilities(ConfigOptions(home="home", proxy=False), **external)["mcp"][
            "available"
        ], name

    agent = {
        "PI_AGENT_RUNTIME_URL": "http://agent-runtime:8002",
        "AGENT_RUNTIME_TOKEN": "hunter2-secret",
    }
    api_alone = ConfigOptions(external=True, ui=False)
    container = capabilities(api_alone, METRIC_RUNNER_MODE="local", **agent)
    assert names(container) == set(container) - {"agent_sandbox"}
    assert "AGENT_SANDBOX_SOCKET" in container["agent_sandbox"]["reason"]
    sandbox = _env(tmp_path, AGENT_SANDBOX_SOCKET="/run/sandbox.sock", **agent)
    view = _view(capsys, tmp_path, sandbox, ConfigOptions(home="home"), show_sources=True)
    assert view["capabilities"]["agent_sandbox"] == {"available": True, "reason": None}
    assert view["sources"]["capabilities.agent_sandbox.available"] == "env"

    # An unusable path is reported as a missing feature, not as a crash.
    long_path = _env(tmp_path, METRIC_RUNNER_SOCKET="/tmp/" + "x" * 2048)
    view = _view(capsys, tmp_path, long_path, ConfigOptions(home="home"))
    assert view["capabilities"]["metric_script_runner"]["available"] is False


@pytest.fixture
def built_ui(tmp_path: Path) -> Path:
    ui_dir = tmp_path / "ui-dist"
    ui_dir.mkdir()
    (ui_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return ui_dir


@pytest.mark.parametrize(
    ("bundled", "ui", "ui_dir", "prefect", "source"),
    [
        (True, None, None, False, "default"),
        (True, False, None, True, "default"),
        (False, None, None, True, "default"),
        (False, None, "ui-dist", False, "cli"),
    ],
)
def test_external_view_agrees_with_the_server_it_describes(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    built_ui: Path,
    bundled: bool,
    ui: bool | None,
    ui_dir: str | None,
    prefect: bool,
    source: str,
) -> None:
    """``start --external`` and ``config view --external`` find the same UI to serve."""
    import uvicorn

    from qdash.common.capabilities import resolve_runtime_capabilities
    from qdash.runtime import server, web

    monkeypatch.setattr(web, "WEB_DIR", built_ui if bundled else tmp_path / "none")
    monkeypatch.setattr(server, "checkout_ui_dir", lambda: None)
    options = ConfigOptions(external=True, ui=ui, ui_dir=ui_dir)

    view = _view(capsys, tmp_path, _env(tmp_path), options, show_sources=True)

    assert view["capabilities"]["prefect_proxy"]["available"] is prefect
    assert view["sources"]["capabilities.prefect_proxy.available"] == source

    monkeypatch.setattr(uvicorn, "run", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("QDASH_UI_DIR", "")
    monkeypatch.delenv("QDASH_MANAGED_PROXY", raising=False)
    monkeypatch.chdir(tmp_path)
    start = server.ServerOptions(
        skip_migrations=True, ui=ui, ui_dir=Path(ui_dir) if ui_dir is not None else None
    )
    server.start_server(start)
    assert resolve_runtime_capabilities(os.environ).prefect_proxy.available is prefect


@pytest.mark.parametrize("action", ["view", "validate"])
def test_the_ui_options_need_external_and_a_built_ui(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, action: str
) -> None:
    from qdash.cli import main as cli

    argv = ["server", "config", action, "--home", str(tmp_path / "home"), "--json"]
    for option in (["--no-ui"], ["--ui-dir", str(tmp_path)]):
        assert cli.main([*argv, *option]) == cli.EXIT_USAGE
        assert "need --external" in capsys.readouterr().err
    assert cli.main([*argv, "--external", "--ui-dir", str(tmp_path)]) == cli.EXIT_USAGE
    assert "holds no built UI" in capsys.readouterr().err


def test_view_text_and_sources_cover_the_capabilities(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    environ = _env(
        tmp_path,
        PI_AGENT_RUNTIME_URL="http://user:hunter2-secret@agent:8002",
        AGENT_RUNTIME_TOKEN="hunter2-secret",
    )
    options = ConfigOptions(home="home")
    sources = _view(capsys, tmp_path, environ, options, show_sources=True)["sources"]
    assert sources["capabilities.agent_runtime.available"] == "env"
    assert sources["capabilities.prefect_proxy.available"] == "instance-default"

    assert run_view(options, environ=environ, cwd=tmp_path) == 0
    text = capsys.readouterr().out
    assert re.search(r"^  agent_runtime\.available +True$", text, re.MULTILINE)
    assert "hunter2-secret" not in text


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("/missing/s3cret/caddy", "does not exist or is not a file"),
        ("{tmp}", "does not exist or is not a file"),
        ("{tmp}/plain", "is not executable"),
        ("~no-such-account-qdash/s3cret/caddy", "home directory (~) that cannot be determined"),
    ],
    ids=["missing", "directory", "not-executable", "unknown-home"],
)
def test_validate_refuses_a_caddy_path_the_start_refuses(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    value: str,
    reason: str,
) -> None:
    from qdash.runtime.binaries import caddy

    def never(*_args: object, **_kwargs: object) -> None:
        pytest.fail("validate downloads nothing")

    monkeypatch.setattr(caddy, "resolve_caddy", never)
    monkeypatch.setattr(caddy, "download", never)
    (tmp_path / "plain").write_text("x", encoding="utf-8")
    environ = _env(tmp_path, QDASH_CADDY_PATH=value.format(tmp=tmp_path))

    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="h"))
    assert (status, report["ok"]) == (1, False)
    assert _codes(report, "errors") == ["caddy-path"]
    message = report["errors"][0]["message"]
    assert message.startswith("QDASH_CADDY_PATH ")
    assert reason in message
    assert "s3cret" not in message, "a value pasted into the wrong variable is not repeated"

    for options in (ConfigOptions(home="h", proxy=False), ConfigOptions(external=True)):
        _status, report = _validate(capsys, tmp_path, environ, options)
        assert "caddy-path" not in _codes(report, "errors"), "no Caddy runs"


def test_validate_accepts_an_executable_caddy_path(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    binary = tmp_path / "caddy"
    binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    binary.chmod(0o755)
    for value in (str(binary), ""):
        environ = _env(tmp_path, QDASH_CADDY_PATH=value)
        assert _validate(capsys, tmp_path, environ, ConfigOptions(home="h"))[0] == 0


@pytest.mark.parametrize(
    ("installed", "extra", "available"),
    [
        ("1.12.0", {}, True),
        ("1.0.13.post1.dev1892", {}, False),
        ("unknown", {"QDASH_MCP_PATH": " ", "QDASH_MCP_VERSION": ""}, False),
        ("1.0.13.post1.dev1892", {"QDASH_MCP_PATH": "/m/qdash-mcp"}, True),
        ("1.0.13.post1.dev1892", {"QDASH_MCP_VERSION": "1.12.0"}, True),
        ("1.0.13.post1.dev1892", {"QDASH_MCP_URL": "http://127.0.0.1:8003"}, True),
        ("1.0.13.post1.dev1892", {"PI_AGENT_RUNTIME_URL": "http://127.0.0.1:8002"}, True),
    ],
)
def test_view_reports_mcp_as_the_start_would_serve_it(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    installed: str,
    extra: dict[str, str],
    available: bool,
) -> None:
    from qdash.common.capabilities import MCP_DISABLED_REASON
    from qdash.runtime.binaries import mcp

    monkeypatch.setattr(version, "qdash_version", lambda: installed)
    monkeypatch.setattr(mcp, "resolve_mcp", lambda *_a, **_k: pytest.fail("view resolves nothing"))
    view = _view(capsys, tmp_path, _env(tmp_path, **extra), ConfigOptions(home="home"))
    reason = None if available else MCP_DISABLED_REASON
    assert view["capabilities"]["mcp"] == {"available": available, "reason": reason}


def test_validate_refuses_an_mcp_path_the_start_refuses(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    environ = _env(tmp_path, QDASH_MCP_PATH="/missing/s3cret/qdash-mcp")
    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="h"))
    assert status == 1
    assert _codes(report, "errors") == ["mcp-path"]
    message = report["errors"][0]["message"]
    assert message.startswith("QDASH_MCP_PATH does not exist")
    assert "--no-mcp" in message
    assert "s3cret" not in message

    for options in (
        ConfigOptions(home="h", mcp=False),
        ConfigOptions(home="h", proxy=False),
        ConfigOptions(external=True),
    ):
        _status, report = _validate(capsys, tmp_path, environ, options)
        assert "mcp-path" not in _codes(report, "errors"), "no qdash-mcp runs"
    environ["QDASH_MCP_URL"] = "http://127.0.0.1:8003/mcp"
    assert _validate(capsys, tmp_path, environ, ConfigOptions(home="h"))[0] == 0

    binary = tmp_path / "qdash-mcp"
    binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    binary.chmod(0o755)
    usable = _env(tmp_path, QDASH_MCP_PATH=str(binary))
    assert _validate(capsys, tmp_path, usable, ConfigOptions(home="h"))[0] == 0


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("QDASH_MCP_URL", "mcp-url"),
        ("QDASH_MCP_VERSION", "mcp-version"),
    ],
)
def test_validate_refuses_mcp_settings_the_start_refuses(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str, code: str
) -> None:
    environ = _env(tmp_path, **{name: "s3cret"})
    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="h"))
    assert status == 1
    assert _codes(report, "errors") == [code]
    assert report["errors"][0]["message"].startswith(f"{name} must be")
    assert "s3cret" not in report["errors"][0]["message"]
    _status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="h", proxy=False))
    assert code not in _codes(report, "errors")


@pytest.mark.parametrize(
    ("installed", "extra", "options", "agent", "mcp"),
    [
        ("1.12.0", {"OPENAI_API_KEY": "hunter2-secret"}, ConfigOptions(home="home"), True, True),
        (
            "1.12.0",
            {"OPENAI_API_KEY": "hunter2-secret"},
            ConfigOptions(home="home", agent=False),
            False,
            True,
        ),
        (
            "1.12.0",
            {"OPENAI_API_KEY": "hunter2-secret"},
            ConfigOptions(home="home", mcp=False),
            True,
            False,
        ),
        (
            "1.12.0",
            {"OPENAI_API_KEY": "hunter2-secret"},
            ConfigOptions(home="home", proxy=False),
            True,
            False,
        ),
        ("1.12.0", {"OPENAI_API_KEY": " "}, ConfigOptions(home="home"), False, True),
        ("0.0.0", {"OPENAI_API_KEY": "hunter2-secret"}, ConfigOptions(home="home"), False, False),
        ("0.0.0", {"QDASH_AGENT_RUNTIME_PATH": "/bin/sh"}, ConfigOptions(home="home"), True, True),
        (
            "0.0.0",
            {"QDASH_AGENT_RUNTIME_PATH": "/bin/sh"},
            ConfigOptions(home="home", agent=False),
            False,
            False,
        ),
    ],
)
def test_view_reports_the_managed_agent_runtime_as_the_start_would_run_it(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    installed: str,
    extra: dict[str, str],
    options: ConfigOptions,
    agent: bool,
    mcp: bool,
) -> None:
    monkeypatch.setattr(version, "qdash_version", lambda: installed)
    view = _view(capsys, tmp_path, _env(tmp_path, **extra), options)
    assert view["capabilities"]["agent_runtime"]["available"] is agent
    assert view["capabilities"]["mcp"]["available"] is mcp

    # Neither the missing token file nor the internal address is a problem of the user's.
    status, report = _validate(capsys, tmp_path, _env(tmp_path, **extra), options)
    assert status == 0
    assert not [code for code in _codes(report, "warnings") if code.startswith("agent-runtime")]
    assert "hunter2-secret" not in json.dumps([view, report])


@pytest.mark.parametrize(
    ("extra", "code", "reason"),
    [
        (
            {"QDASH_AGENT_RUNTIME_PATH": "/missing/s3cret/agent"},
            "agent-runtime-path",
            "QDASH_AGENT_RUNTIME_PATH does not exist",
        ),
        (
            {"QDASH_AGENT_RUNTIME_VERSION": "s3cret", "OPENAI_API_KEY": "s3cret"},
            "agent-runtime-version",
            "QDASH_AGENT_RUNTIME_VERSION must be",
        ),
    ],
)
def test_validate_refuses_agent_runtime_settings_the_start_refuses(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    extra: dict[str, str],
    code: str,
    reason: str,
) -> None:
    environ = _env(tmp_path, **extra)
    for options in (ConfigOptions(home="h"), ConfigOptions(home="h", proxy=False)):
        status, report = _validate(capsys, tmp_path, environ, options)
        assert status == 1
        assert _codes(report, "errors") == [code]
        assert report["errors"][0]["message"].startswith(reason)
        assert "s3cret" not in report["errors"][0]["message"]
    for options in (ConfigOptions(home="h", agent=False), ConfigOptions(external=True)):
        _status, report = _validate(capsys, tmp_path, environ, options)
        assert code not in _codes(report, "errors"), "no managed Agent Runtime runs"


@pytest.mark.parametrize("action", ["view", "validate"])
@pytest.mark.parametrize(
    ("flag", "expected"),
    [("--no-mcp", ConfigOptions(mcp=False)), ("--no-agent", ConfigOptions(agent=False))],
)
def test_a_service_left_out_is_an_option_of_the_command_but_not_with_external(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    flag: str,
    expected: ConfigOptions,
) -> None:
    seen: list[ConfigOptions] = []

    def record(options: ConfigOptions, **_kwargs: object) -> int:
        seen.append(options)
        return 0

    monkeypatch.setattr(f"qdash.cli.config.run_{action}", record)
    assert cli.main(["server", "config", action, flag]) == 0
    assert seen == [expected]
    argv = ["server", "config", action, flag, "--external"]
    assert cli.main(argv) == cli.EXIT_USAGE
    assert f"{flag} cannot be combined with --external" in capsys.readouterr().err


@pytest.mark.parametrize("action", ["view", "validate"])
def test_the_command_takes_no_proxy_but_not_with_external(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    action: str,
) -> None:
    from qdash.cli import main as cli

    for name in ("QDASH_PREFECT_PUBLIC_URL", "CLIENT_URL", "UI_PORT", "API_PORT"):
        monkeypatch.delenv(name, raising=False)
    argv = ["server", "config", action, "--home", str(tmp_path / "home"), "--no-proxy", "--json"]
    assert cli.main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    if action == "view":
        assert report["public"]["prefect_public_url"] == "http://127.0.0.1:4200"
    assert cli.main([*argv, "--external"]) == cli.EXIT_USAGE
    assert "--no-proxy cannot be combined with --external" in capsys.readouterr().err


def test_sources_name_each_origin(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    env_file = tmp_path / "site.env"
    env_file.write_text("QDASH_LOG_DIR=file-logs\nDEFAULT_BACKEND=from-file\n", encoding="utf-8")
    environ = _env(tmp_path, DEFAULT_BACKEND="qubex_emulator")
    options = ConfigOptions(home="home", env_file=str(env_file), config_dir="cfg")

    view = _view(capsys, tmp_path, environ, options, show_sources=True)

    sources = view["sources"]
    assert sources["home"] == "cli"
    assert sources["paths.config_dir"] == "cli"
    assert view["paths"]["config_dir"] == str((tmp_path / "cfg").resolve())
    assert sources["paths.log_dir"] == "env-file"
    assert view["paths"]["log_dir"] == str((tmp_path / "file-logs").resolve())
    # The shell wins over the file.
    assert (view["backend"]["default_backend"], sources["backend.default_backend"]) == (
        "qubex_emulator",
        "env",
    )
    assert sources["paths.calib_data_dir"] == "instance-default"
    assert sources["mongo.host"] == "instance-default"
    assert sources["worker.work_pool"] == "default"


def test_public_urls_name_the_public_host_as_their_source(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    env_file = tmp_path / "site.env"
    env_file.write_text("CLIENT_URL=https://client.example\n", encoding="utf-8")
    host = _env(tmp_path, QDASH_PUBLIC_HOST="qdash.example")

    def public(options: ConfigOptions, environ: dict[str, str]) -> list[tuple[str, str]]:
        view = _view(capsys, tmp_path, environ, options, show_sources=True)
        return [
            (view["public"][name], view["sources"][f"public.{name}"])
            for name in ("public_url", "prefect_public_url")
        ]

    external = ConfigOptions(external=True)
    assert public(external, _env(tmp_path)) == [
        ("http://localhost:5714", "default"),
        ("http://localhost:5714/prefect", "default"),
    ]
    assert public(external, host) == [
        ("http://qdash.example:5714", "env"),
        ("http://qdash.example:5714/prefect", "env"),
    ]
    # CLIENT_URL, then QDASH_PREFECT_PUBLIC_URL for Prefect, still come first.
    with_client = ConfigOptions(external=True, env_file=str(env_file))
    assert public(with_client, host) == [
        ("https://client.example", "env-file"),
        ("https://client.example/prefect", "env-file"),
    ]
    prefect = host | {"QDASH_PREFECT_PUBLIC_URL": "https://prefect.example"}
    assert public(with_client, prefect) == [
        ("https://client.example", "env-file"),
        ("https://prefect.example", "env"),
    ]


def test_text_view_lists_sources(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    status = run_view(
        ConfigOptions(home="home"), show_sources=True, environ=_env(tmp_path), cwd=tmp_path
    )
    out = capsys.readouterr().out
    assert status == 0
    assert out.startswith("QDash server configuration (managed)")
    assert "[instance-default]" in out
    assert "[cli]" in out


def test_env_file_is_read_into_a_copy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    env_file = tmp_path / "site.env"
    env_file.write_text("QDASH_CONFIG_PARITY_PROBE=from-file\nDEFAULT_BACKEND=x\n")
    monkeypatch.delenv("QDASH_CONFIG_PARITY_PROBE", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    before = dict(os.environ)

    status = cli.main(
        ["server", "config", "view", "--home", str(tmp_path / "h"), "--env-file", str(env_file)]
    )

    assert status == 0
    assert dict(os.environ) == before
    assert "QDASH_CONFIG_PARITY_PROBE" not in os.environ
    capsys.readouterr()


@pytest.mark.parametrize("action", ["view", "validate"])
def test_missing_env_file_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, action: str
) -> None:
    status = cli.main(["server", "config", action, "--env-file", str(tmp_path / "missing.env")])
    assert status == 2
    assert "no such file" in capsys.readouterr().err


def test_external_view_redacts_every_secret(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    environ = _env(
        tmp_path,
        MONGO_HOST="db.example",
        MONGO_PORT="27017",
        MONGO_INITDB_ROOT_USERNAME="root",
        MONGO_INITDB_ROOT_PASSWORD="hunter2-secret",
        PREFECT_API_URL="http://user:prefect-secret@prefect.example/api",
        CLIENT_URL="https://user:client-secret@qdash.example",
        GITHUB_TOKEN="gh-secret",
    )
    options = ConfigOptions(external=True)

    view = _view(capsys, tmp_path, environ, options, show_sources=True)
    assert view["mongo"]["username"] == "root"
    assert view["mongo"]["password"] == REDACTED
    assert view["prefect"]["api_url"] == "http://***@prefect.example/api"
    assert view["public"]["public_url"] == "https://***@qdash.example"

    run_view(options, show_sources=True, environ=environ, cwd=tmp_path)
    run_validate(options, environ=environ, cwd=tmp_path, container=False)
    printed = json.dumps(view) + capsys.readouterr().out
    assert not [secret for secret in SECRETS if secret in printed]


def test_managed_view_hides_the_stored_credentials(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    layout = InstanceLayout(tmp_path / "home")
    layout.config_dir.mkdir(parents=True)
    layout.credentials_file.write_text(
        json.dumps({"username": "qdash-admin", "password": "stored-secret"})
    )
    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions(home=str(layout.home)))
    assert view["mongo"]["username"] == "qdash-admin"
    assert view["mongo"]["password"] == REDACTED
    assert "stored-secret" not in json.dumps(view)


def test_clean_managed_configuration_is_valid(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    status, report = _validate(capsys, tmp_path, _env(tmp_path), ConfigOptions(home="home"))
    assert status == 0
    assert report["ok"] is True
    assert report["errors"] == report["warnings"] == []


def test_home_in_the_sdk_config_dir_is_an_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    home = tmp_path / "xdg-config" / "qdash" / "server"
    status, report = _validate(capsys, tmp_path, _env(tmp_path), ConfigOptions(home=str(home)))
    assert status == 1
    assert _codes(report, "errors") == ["sdk-config-conflict"]


def test_override_dir_holding_config_toml_is_an_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    override = tmp_path / "site"
    override.mkdir()
    (override / "config.toml").write_text("[default]\n")
    status, report = _validate(
        capsys, tmp_path, _env(tmp_path), ConfigOptions(home="h", config_override_dir="site")
    )
    assert status == 1
    assert _codes(report, "errors") == ["sdk-config-conflict"]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("UI_PORT", "70000"),
        ("UI_PORT", "abc"),
        ("API_PORT", "0"),
        ("QDASH_MONGO_MAX_POOL_SIZE", "0"),
        ("OMP_NUM_THREADS", "two"),
        ("QDASH_SLOW_REQUEST_MS", "fast"),
    ],
)
def test_invalid_numbers_are_errors(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str, value: str
) -> None:
    environ = _env(tmp_path, **{name: value})
    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(external=True))
    assert status == 1
    # One error per variable, even when Settings rejects it too.
    assert _codes(report, "errors") == ["invalid-number"]
    assert name in report["errors"][0]["message"]


def test_settings_rejections_are_errors(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    environ = _env(tmp_path, API_CORS_ORIGINS="{not json")
    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(external=True))
    assert status == 1
    assert _codes(report, "errors") == ["invalid-setting"]


def test_broken_override_yaml_is_an_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    override = tmp_path / "site" / "app"
    override.mkdir(parents=True)
    (override / "settings.yaml").write_text("ok: true\n")
    (override / "plugins.yml").write_text("backends: [unclosed\n")
    status, report = _validate(
        capsys, tmp_path, _env(tmp_path), ConfigOptions(home="h", config_override_dir="site")
    )
    assert status == 1
    assert _codes(report, "errors") == ["override-yaml"]
    assert "plugins.yml" in report["errors"][0]["message"]


COMPOSE_ENV = {
    "MONGO_HOST": "mongo",
    "PREFECT_API_URL": "http://prefect-server:4200/api",
    "QUBEX_CONFIG_PATH": "/app/qdash-parity-missing/qubex-config",
    "CALIB_TASKS_EXTRA_PATHS": "/app/qdash-parity-missing/calibtasks",
}


@pytest.mark.parametrize("external", [False, True])
def test_compose_values_are_warnings_outside_a_container(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, external: bool
) -> None:
    options = ConfigOptions(home=None if external else "h", external=external)
    status, report = _validate(capsys, tmp_path, _env(tmp_path, **COMPOSE_ENV), options)
    assert status == 0
    assert report["errors"] == []
    assert _codes(report, "warnings") == ["compose-value"] * 4
    messages = " ".join(finding["message"] for finding in report["warnings"])
    assert "MONGO_HOST=mongo" in messages
    assert "prefect-server" in messages
    assert "CALIB_TASKS_EXTRA_PATHS" in messages
    assert ("a managed instance replaces it" in messages) is not external


def test_compose_values_are_expected_in_a_container(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    options = ConfigOptions(external=True)
    environ = _env(tmp_path, **COMPOSE_ENV)
    status, report = _validate(capsys, tmp_path, environ, options, container=True)
    assert status == 0
    assert report["warnings"] == []
    assert _codes(report, "notes") == ["container"]


@pytest.mark.parametrize(
    ("extra", "codes"),
    [
        ({"UI_PORT": "3000"}, ["public-url", "deprecated-env-var"]),
        ({"CLIENT_URL": "http://localhost:3000"}, ["public-url"]),
        # The Compose UI port is the managed default, so a Compose .env now matches it.
        ({"UI_PORT": "5714"}, ["deprecated-env-var"]),
        ({"CLIENT_URL": "http://localhost:5714"}, []),
    ],
)
def test_compose_ui_port_misses_a_managed_instance(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, extra: dict[str, str], codes: list[str]
) -> None:
    status, report = _validate(capsys, tmp_path, _env(tmp_path, **extra), ConfigOptions(home="h"))
    assert status == 0
    assert sorted(_codes(report, "warnings")) == sorted(codes)


def test_qdash_port_serves_the_links_of_a_managed_instance(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    environ = _env(tmp_path, QDASH_PORT="5714", API_PORT="6000")
    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="h"))
    assert status == 0
    assert report["warnings"] == []
    view = _view(capsys, tmp_path, environ, ConfigOptions(home="h"))
    assert view["public"]["public_url"] == "http://127.0.0.1:5714"
    assert view["ports"]["public_port"] == 5714
    # A managed instance serves on QDASH_PORT; the legacy API_PORT follows it.
    assert view["ports"]["api_port"] == 5714


@pytest.mark.parametrize("legacy", [{}, {"UI_PORT": "6600"}])
@pytest.mark.parametrize("proxy", [True, False])
def test_client_url_keeps_the_qdash_port_of_a_managed_instance(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, legacy: dict[str, str], proxy: bool
) -> None:
    """CLIENT_URL names the links; the port the instance serves is still QDASH_PORT."""
    environ = _env(tmp_path, QDASH_PORT="6100", CLIENT_URL="https://qdash.example.org", **legacy)
    view = _view(capsys, tmp_path, environ, ConfigOptions(home="h", proxy=proxy))
    assert view["ports"]["public_port"] == 6100
    assert view["public"]["public_url"] == "https://qdash.example.org"


@pytest.mark.parametrize(
    ("name", "replacement"),
    [
        ("UI_PORT", "QDASH_PORT"),
        ("QDASH_CONFIG_OVERRIDE_PATH", "QDASH_CONFIG_OVERRIDE_DIR"),
        ("CONFIG_PATH", "QUBEX_CONFIG_PATH"),
    ],
)
@pytest.mark.parametrize("container", [False, True])
def test_legacy_variables_are_deprecated_but_valid(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    name: str,
    replacement: str,
    container: bool,
) -> None:
    environ = _env(tmp_path, **{name: "5715" if name == "UI_PORT" else "./config.local"})
    status, report = _validate(
        capsys, tmp_path, environ, ConfigOptions(external=True), container=container
    )
    assert status == 0
    assert report["errors"] == []
    deprecated = [w for w in report["warnings"] if w["code"] == "deprecated-env-var"]
    assert len(deprecated) == 1
    assert name in deprecated[0]["message"]
    assert replacement in deprecated[0]["message"]


@pytest.mark.parametrize("value", ["", "  "])
def test_a_blank_legacy_variable_is_not_reported(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, value: str
) -> None:
    environ = _env(tmp_path, UI_PORT=value, QDASH_CONFIG_OVERRIDE_PATH=value, CONFIG_PATH=value)
    _status, report = _validate(capsys, tmp_path, environ, ConfigOptions(external=True))
    assert "deprecated-env-var" not in _codes(report, "warnings")


def test_text_validate_reports_errors(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    status = run_validate(
        ConfigOptions(external=True),
        environ=_env(tmp_path, UI_PORT="99999"),
        cwd=tmp_path,
        container=False,
    )
    out = capsys.readouterr().out
    assert status == 1
    assert "error: UI_PORT must be a port between 1 and 65535" in out
    assert "1 error(s)" in out


def test_cli_parses_every_option(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    status = cli.main(
        [
            "server",
            "config",
            "view",
            "--home",
            "h",
            "--config-dir",
            "c",
            "--config-override-dir",
            "o",
            "--log-dir",
            "l",
            "--calib-data-dir",
            "d",
            "--show-sources",
            "--json",
        ]
    )
    view = json.loads(capsys.readouterr().out)
    assert status == 0
    assert view["paths"]["log_dir"] == str((tmp_path / "l").resolve())
    assert view["paths"]["calib_data_dir"] == str((tmp_path / "d").resolve())
    assert view["paths"]["config_override_dir"] == str((tmp_path / "o").resolve())
    assert {view["sources"][f"paths.{key}"] for key in ("log_dir", "calib_data_dir")} == {"cli"}


LEAKED = "REVIEW_SECRET"


def _validate_both_ways(tmp_path: Path, environ: dict[str, str], options: ConfigOptions) -> None:
    """Run validate as text, then as JSON; each must exit 1."""
    for as_json in (False, True):
        status = run_validate(
            options, as_json=as_json, environ=environ, cwd=tmp_path, container=False
        )
        assert status == 1


@pytest.mark.parametrize(
    "value",
    [
        f"[{LEAKED}",  # an unclosed flow sequence, quoted in the snippet
        f"*{LEAKED}",  # an undefined alias, quoted in the problem itself
        f"!{LEAKED} value",  # an unknown tag, quoted in the problem itself
    ],
)
def test_broken_yaml_never_echoes_its_text(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, value: str
) -> None:
    override = tmp_path / "site" / "app"
    override.mkdir(parents=True)
    (override / "settings.yaml").write_text(f"database:\n  password: {value}\n")
    options = ConfigOptions(home="h", config_override_dir="site")

    _validate_both_ways(tmp_path, _env(tmp_path), options)
    captured = capsys.readouterr()

    assert LEAKED not in captured.out + captured.err
    text, document = captured.out.split("{", 1)
    report = json.loads("{" + document)
    assert _codes(report, "errors") == ["override-yaml"]
    message = report["errors"][0]["message"]
    assert "settings.yaml cannot be read as YAML" in message
    assert re.search(r"cannot be read as YAML: invalid YAML at line \d+, column \d+$", message)
    assert re.search(r"invalid YAML at line \d+, column \d+", text)


@pytest.mark.parametrize("name", ["QDASH_MONGO_MAX_POOL_SIZE", "API_PORT", "UI_PORT"])
@pytest.mark.parametrize("external", [False, True])
def test_invalid_values_never_echo_credentials(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str, external: bool
) -> None:
    environ = _env(tmp_path, **{name: f"https://user:{LEAKED}@host"})
    options = ConfigOptions(home=None if external else "h", external=external)

    _validate_both_ways(tmp_path, environ, options)
    run_view(options, show_sources=True, environ=environ, cwd=tmp_path)
    run_view(options, show_sources=True, as_json=True, environ=environ, cwd=tmp_path)
    captured = capsys.readouterr()

    assert LEAKED not in captured.out + captured.err
    assert f"{name} must be" in captured.out


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("API_PORT", "oops"),
        ("UI_PORT", "99999"),
        ("MONGO_PORT", "oops"),
        ("PREFECT_PORT", "0"),
        ("UI_DEV_PORT", "65536"),
    ],
)
def test_managed_mode_reports_ports_the_instance_replaces(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str, value: str
) -> None:
    status, report = _validate(
        capsys, tmp_path, _env(tmp_path, **{name: value}), ConfigOptions(home="h")
    )
    assert status == 1
    assert report["ok"] is False
    assert _codes(report, "errors") == ["invalid-number"]
    assert report["errors"][0]["message"] == f"{name} must be a port between 1 and 65535"


def test_managed_view_still_renders_with_an_invalid_api_port(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    view = _view(capsys, tmp_path, _env(tmp_path, API_PORT="oops"), ConfigOptions(home="h"))
    assert view["ports"]["api_port"] == 5714


def _plugin_file(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / "site" / "plugins" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


SITE = ConfigOptions(home="h", config_override_dir="site")


def test_view_shows_plugin_files_without_their_values(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    slack = _plugin_file(
        tmp_path, "slack.yaml", f"config:\n  channel_id: C1\n  bot_token: {LEAKED}\n"
    )
    _plugin_file(tmp_path, "my-lab.yaml", "enabled: false\n")

    view = _view(capsys, tmp_path, _env(tmp_path), SITE, show_sources=True)

    layout = InstanceLayout((tmp_path / "h").resolve())
    assert view["paths"]["plugins_data_dir"] == str(layout.plugins_data_dir)
    assert view["sources"]["paths.plugins_data_dir"] == "instance-default"
    plugins = view["plugins"]
    assert plugins["error"] is None
    assert plugins["override_files"] == [str(slack.parent / "my-lab.yaml"), str(slack)]
    assert plugins["entries"]["slack"] == {
        "enabled": True,
        "config_keys": ["bot_token", "channel_id"],
        "override_file": str(slack),
    }
    assert plugins["entries"]["my-lab"]["enabled"] is False
    assert view["sources"]["plugins.entries.slack.config_keys"] == "config-file"
    assert LEAKED not in json.dumps(view)


def test_text_view_lists_plugin_settings_by_name(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _plugin_file(tmp_path, "slack.yaml", f"config:\n  channel_id: C1\n  bot_token: {LEAKED}\n")

    status = run_view(SITE, show_sources=True, environ=_env(tmp_path), cwd=tmp_path)
    out = capsys.readouterr().out

    assert status == 0
    assert re.search(r"entries\.slack\.config_keys\s+bot_token, channel_id\s+\[config-file\]", out)
    assert LEAKED not in out


def test_external_view_has_no_plugins_data_dir_without_a_home(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions(external=True))

    assert view["paths"]["plugins_data_dir"] is None


def test_external_view_keeps_the_spaces_of_qdash_home(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    home = tmp_path / "site "
    env = _env(tmp_path, QDASH_HOME=str(home))

    view = _view(capsys, tmp_path, env, ConfigOptions(external=True))

    assert view["paths"]["plugins_data_dir"] == str(home.resolve() / "data" / "plugins")
    assert resolve_plugin_data_dir("slack", environ=env).parent == home.resolve() / "data/plugins"


def test_view_reports_a_plugin_configuration_that_cannot_load(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _plugin_file(tmp_path, "slack.yaml", f"enabled: {LEAKED}\n")

    view = _view(capsys, tmp_path, _env(tmp_path), SITE)

    assert view["plugins"]["entries"] == {}
    assert "plugins.slack.enabled: bool_parsing" in view["plugins"]["error"]
    assert LEAKED not in json.dumps(view)


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("slack.yaml", f"webhook_url: {LEAKED}\n", "sets 'webhook_url'"),
        ("slack.yaml", f"- {LEAKED}\n", "must hold a mapping"),
        ("slack.yaml", f"enabled: {LEAKED}\n", "plugins.slack.enabled: bool_parsing"),
        ("Slack Bot.yaml", "enabled: true\n", "file name is not a plugin id"),
    ],
)
def test_unusable_plugin_files_are_errors_without_their_values(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str, content: str, expected: str
) -> None:
    _plugin_file(tmp_path, name, content)

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 1
    assert _codes(report, "errors") == ["plugin-config"]
    assert expected in report["errors"][0]["message"]
    assert LEAKED not in json.dumps(report)


def test_a_plugin_file_that_does_not_parse_is_reported_once(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _plugin_file(tmp_path, "slack.yaml", f"config:\n  token: [{LEAKED}\n")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 1
    assert _codes(report, "errors") == ["override-yaml"]
    assert LEAKED not in json.dumps(report)


def test_a_plugin_file_linked_out_of_the_override_is_an_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    outside = tmp_path / "outside.yaml"
    outside.write_text(f"config:\n  token: {LEAKED}\n", encoding="utf-8")
    (tmp_path / "site" / "plugins").mkdir(parents=True)
    (tmp_path / "site" / "plugins" / "slack.yaml").symlink_to(outside)

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 1
    assert _codes(report, "errors") == ["plugin-config"]
    assert "symbolic link out of" in report["errors"][0]["message"]


def test_valid_plugin_files_pass_and_a_yml_file_is_a_warning(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _plugin_file(tmp_path, "slack.yaml", "enabled: true\nconfig:\n  channel_id: C1\n")
    ignored = _plugin_file(tmp_path, "my-lab.yml", "enabled: false\n")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 0
    assert _codes(report, "errors") == []
    assert _codes(report, "warnings") == ["plugin-config"]
    assert str(ignored) in report["warnings"][0]["message"]


@pytest.mark.parametrize("timeout", ["-1", "-987654.25"])
def test_a_config_its_plugin_schema_rejects_fails_validation_without_values(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, timeout: str
) -> None:
    pytest.importorskip("qdash_slack")
    _plugin_file(
        tmp_path,
        "slack.yaml",
        f"config:\n  timeout_seconds: {timeout}\n  bot_token: {LEAKED}\n  channel_id: C1\n",
    )

    outputs: dict[bool, str] = {}
    for as_json in (False, True):
        status = run_validate(
            SITE, as_json=as_json, environ=_env(tmp_path), cwd=tmp_path, container=False
        )
        assert status == 1
        captured = capsys.readouterr()
        outputs[as_json] = captured.out + captured.err

    report = json.loads(outputs[True])
    assert report["ok"] is False
    assert _codes(report, "errors") == ["plugin-config"]
    message = report["errors"][0]["message"]
    assert "Plugin 'slack' config is rejected by" in message
    assert "(message withheld)" in message
    assert "plugin-config" in outputs[False]
    for output in outputs.values():
        assert LEAKED not in output
        assert re.search(rf"(?<![\w/.-]){re.escape(timeout)}(?![\d.])", output) is None


def test_a_disabled_plugins_config_is_not_checked_against_its_schema(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    pytest.importorskip("qdash_slack")
    _plugin_file(tmp_path, "slack.yaml", "enabled: false\nconfig:\n  timeout_seconds: -1\n")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 0
    assert _codes(report, "errors") == []


def test_a_config_its_plugin_schema_accepts_passes(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    pytest.importorskip("qdash_slack")
    _plugin_file(tmp_path, "slack.yaml", "config:\n  timeout_seconds: 3\n  channel_id: C1\n")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 0
    assert report["ok"] is True


def test_a_plugin_schema_reads_the_env_file_and_leaves_os_environ_alone(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("qdash_slack")
    monkeypatch.delenv("QDASH_SLACK_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("QDASH_SLACK_BOT_TOKEN", raising=False)
    env_file = tmp_path / "site.env"
    env_file.write_text(
        f"QDASH_SLACK_TIMEOUT_SECONDS=-1\nQDASH_SLACK_BOT_TOKEN={LEAKED}\n"
        "QDASH_SLACK_CHANNEL_ID=C1\n",
        encoding="utf-8",
    )
    options = ConfigOptions(home="h", env_file=str(env_file))
    before = dict(os.environ)

    outputs: dict[bool, str] = {}
    for as_json in (False, True):
        status = run_validate(
            options, as_json=as_json, environ=_env(tmp_path), cwd=tmp_path, container=False
        )
        assert status == 1
        captured = capsys.readouterr()
        outputs[as_json] = captured.out + captured.err

    assert dict(os.environ) == before
    report = json.loads(outputs[True])
    assert report["ok"] is False
    assert _codes(report, "errors") == ["plugin-config"]
    assert "Plugin 'slack' config is rejected by" in report["errors"][0]["message"]
    for output in outputs.values():
        assert LEAKED not in output
        assert re.search(r"(?<![\w/.-])-1(?![\d.])", output) is None


def test_the_environment_is_restored_when_a_schema_raises(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("qdash_slack")
    from qdash.common.plugins import targets

    seen: list[str | None] = []

    def failing(spec: object, raw: object) -> object:
        seen.append(os.environ.get("QDASH_TEST_ONLY_IN_FILE"))
        raise KeyboardInterrupt

    monkeypatch.setattr(targets, "validate_plugin_config", failing)
    env_file = tmp_path / "site.env"
    env_file.write_text("QDASH_TEST_ONLY_IN_FILE=from-file\n", encoding="utf-8")
    before = dict(os.environ)

    with pytest.raises(KeyboardInterrupt):
        run_validate(
            ConfigOptions(home="h", env_file=str(env_file)),
            as_json=True,
            environ=_env(tmp_path),
            cwd=tmp_path,
            container=False,
        )

    assert seen == ["from-file"]
    assert dict(os.environ) == before


@pytest.mark.parametrize(
    ("relative", "content", "setting"),
    [
        ("plugins/slack.yaml", "enable: false\n", None),
        ("app/plugins.yaml", "plugins:\n  slack:\n    enable: false\n", "plugins.slack.enable"),
        ("app/plugins.yaml", "defualt_backend: qubex\n", "defualt_backend"),
        ("app/plugins.yaml", "backends:\n  lab:\n    adaptor: lab:B\n", "backends.lab.adaptor"),
    ],
)
def test_misspelled_plugin_settings_are_errors(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    relative: str,
    content: str,
    setting: str | None,
) -> None:
    path = tmp_path / "site" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 1
    assert _codes(report, "errors") == ["plugin-config"]
    message = report["errors"][0]["message"]
    # A plugin file rejects unknown settings itself; app/plugins.yaml only in validate.
    assert ("sets 'enable'" if setting is None else repr(setting)) in message


def test_settings_inside_a_plugins_config_are_left_to_its_schema(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _plugin_file(tmp_path, "my-lab.yaml", "config:\n  anything_goes: 1\n")
    path = tmp_path / "site" / "app" / "plugins.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("backends:\n  lab:\n    options:\n      free_form: 1\n", encoding="utf-8")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 0, report


@pytest.mark.parametrize(
    "relative", ["plugins/slack.yaml", "app/plugins.yaml", "app/settings.yaml"]
)
def test_a_value_yaml_cannot_convert_is_reported_once_without_it(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, relative: str
) -> None:
    path = tmp_path / "site" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"date: 2026-13-01\nnote: {LEAKED}\n", encoding="utf-8")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)
    view = _view(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 1
    assert _codes(report, "errors") == ["override-yaml"]
    assert "a value YAML cannot convert" in report["errors"][0]["message"]
    for document in (report, view):
        assert LEAKED not in json.dumps(document)
        assert "13-01" not in json.dumps(document)


def test_a_non_string_key_neither_crashes_view_nor_validate(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = tmp_path / "site" / "app" / "plugins.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("1: x\nplugins:\n  2:\n    enabled: true\n", encoding="utf-8")

    view = _view(capsys, tmp_path, _env(tmp_path), SITE)
    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert "Invalid plugin configuration" in view["plugins"]["error"]
    assert status == 1
    assert _codes(report, "errors") == ["plugin-config"]


def test_a_symbolic_link_loop_neither_crashes_view_nor_validate(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "site" / "plugins").mkdir(parents=True)
    loop = tmp_path / "site" / "plugins" / "slack.yaml"
    loop.symlink_to(loop)

    view = _view(capsys, tmp_path, _env(tmp_path), SITE)
    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert "cannot be resolved" in view["plugins"]["error"]
    assert status == 1
    assert "plugin-config" in _codes(report, "errors")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any directory")
def test_an_unlistable_plugins_directory_neither_crashes_view_nor_validate(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    directory = _plugin_file(tmp_path, "slack.yaml", "enabled: true\n").parent
    directory.chmod(0o000)
    try:
        view = _view(capsys, tmp_path, _env(tmp_path), SITE)
        status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)
    finally:
        directory.chmod(0o755)

    assert "cannot be listed" in view["plugins"]["error"]
    assert status == 1
    assert _codes(report, "errors") == ["plugin-config"]


@pytest.mark.parametrize(
    ("given", "expected", "source"),
    [
        ({"QUBEX_CONFIG_PATH": "new", "CONFIG_PATH": "old"}, "new", "env"),
        ({"CONFIG_PATH": "old"}, "old", "env"),
        ({}, None, "default"),
    ],
    ids=["canonical-wins", "legacy-only", "unset"],
)
def test_external_view_shows_the_qubex_tree_by_precedence(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    given: dict[str, str],
    expected: str | None,
    source: str,
) -> None:
    view = _view(
        capsys, tmp_path, _env(tmp_path, **given), ConfigOptions(external=True), show_sources=True
    )
    tree = None if expected is None else str((tmp_path / expected).resolve())
    assert view["paths"]["qubex_config_path"] == tree
    assert view["paths"]["config_path"] == tree
    assert view["sources"]["paths.qubex_config_path"] == source


def test_a_managed_instance_reports_a_missing_container_tree_once(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The instance mirrors QUBEX_CONFIG_PATH into CONFIG_PATH; the path is reported once."""
    missing = "/app/qdash-parity-missing/qubex-config"
    environ = _env(tmp_path, QUBEX_CONFIG_PATH=missing)
    _status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="h"))
    compose = [w for w in report["warnings"] if w["code"] == "compose-value"]
    assert [w["message"].split()[0] for w in compose] == ["QUBEX_CONFIG_PATH"]


def test_a_legacy_workflow_override_is_deprecated_but_valid(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    legacy = tmp_path / "site" / "app" / "workflow.yaml"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("github:\n  branch: lab\n", encoding="utf-8")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 0
    assert report["errors"] == []
    assert _codes(report, "warnings") == ["deprecated-config-file"]
    message = report["warnings"][0]["message"]
    assert str(legacy.resolve()) in message
    assert "seed_import, params_updater, github" in message
    assert str((tmp_path / "site" / "plugins" / "qubex.yaml").resolve()) in message


def test_without_a_legacy_workflow_override_nothing_is_deprecated(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "site" / "app").mkdir(parents=True)
    _status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)
    assert "deprecated-config-file" not in _codes(report, "warnings")


QUBEX_WORKFLOW_CONFIG = """config:
  seed_import:
    params_file_names: [control_amplitude.yaml]
  params_updater:
    parameter_file_map: {t1: t1.yaml}
    extra_file_map: {t1: [t1_extra.yaml]}
    mux_file_names: [capture_delay.yaml]
  github:
    enabled: false
    branch: lab
    params_file_names: [t1.yaml]
"""


def test_qubex_workflow_settings_in_its_plugin_file_pass(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    pytest.importorskip("qdash_qubex")
    _plugin_file(tmp_path, "qubex.yaml", QUBEX_WORKFLOW_CONFIG)

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 0
    assert report["errors"] == []
    assert "plugin-config" not in _codes(report, "warnings")


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("config:\n  github:\n    branche: lab\n", "github.branche: extra_forbidden"),
        ("config:\n  seed_imports: {}\n", "seed_imports: extra_forbidden"),
        ("config:\n  github:\n    enabled: 'yes'\n", "github.enabled: bool_type"),
    ],
)
def test_qubex_workflow_settings_its_schema_rejects_fail(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, content: str, problem: str
) -> None:
    pytest.importorskip("qdash_qubex")
    _plugin_file(tmp_path, "qubex.yaml", content)

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 1
    assert _codes(report, "errors") == ["plugin-config"]
    assert "Plugin 'qubex' config is rejected by" in report["errors"][0]["message"]
    assert problem in report["errors"][0]["message"]


def test_a_managed_view_keeps_an_existing_legacy_tree(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A QUBEX_CONFIG_PATH naming no directory does not hide a CONFIG_PATH naming one."""
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    environ = _env(tmp_path, QUBEX_CONFIG_PATH=str(tmp_path / "missing"), CONFIG_PATH=str(legacy))
    view = _view(capsys, tmp_path, environ, ConfigOptions(home="h"), show_sources=True)
    assert view["paths"]["qubex_config_path"] == str(legacy)
    assert view["paths"]["config_path"] == str(legacy)
    assert view["sources"]["paths.qubex_config_path"] == "env"


def test_an_external_view_keeps_an_existing_legacy_tree(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    environ = _env(tmp_path, QUBEX_CONFIG_PATH=str(tmp_path / "missing"), CONFIG_PATH=str(legacy))
    view = _view(capsys, tmp_path, environ, ConfigOptions(external=True))
    assert view["paths"]["qubex_config_path"] == str(legacy)


@pytest.mark.parametrize("from_file", [False, True], ids=["shell", "env-file"])
def test_a_mirrored_legacy_tree_keeps_its_source(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, from_file: bool
) -> None:
    """The instance copies CONFIG_PATH into QUBEX_CONFIG_PATH; the source stays the user's."""
    tree = tmp_path / "lab-tree"
    environ = _env(tmp_path)
    options = ConfigOptions(home="h")
    if from_file:
        env_file = tmp_path / "site.env"
        env_file.write_text(f"CONFIG_PATH={tree}\n", encoding="utf-8")
        options = ConfigOptions(home="h", env_file=str(env_file))
    else:
        environ["CONFIG_PATH"] = str(tree)
    view = _view(capsys, tmp_path, environ, options, show_sources=True)
    expected = "env-file" if from_file else "env"
    assert view["paths"]["qubex_config_path"] == str(tree)
    assert view["sources"]["paths.qubex_config_path"] == expected
    assert view["sources"]["paths.config_path"] == expected


def test_an_unset_tree_reads_as_the_instance_default(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions(home="h"), show_sources=True)
    assert view["sources"]["paths.qubex_config_path"] == "instance-default"


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("config:\n  github:\n    branch: null\n", "github.branch"),
        ("config:\n  seed_import: null\n", "seed_import"),
        ("config:\n  seed_import:\n    params_file_names: [t1.yml]\n", "seed_import"),
        ("config:\n  params_updater:\n    parameter_file_map: {t1: t1.yml}\n", "params_updater"),
    ],
    ids=["null-branch", "null-seed-import", "seed-yml", "params-updater-yml"],
)
def test_qubex_settings_its_readers_reject_fail_validation(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, content: str, problem: str
) -> None:
    pytest.importorskip("qdash_qubex")
    _plugin_file(tmp_path, "qubex.yaml", content)

    status, report = _validate(capsys, tmp_path, _env(tmp_path), SITE)

    assert status == 1
    assert _codes(report, "errors") == ["plugin-config"]
    assert problem in report["errors"][0]["message"]


def _agent_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return _env(tmp_path, METRIC_RUNNER_SOCKET=str(tmp_path / "none.sock"), **extra)


def test_a_managed_instance_serves_mcp_of_an_external_agent_runtime(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    token = tmp_path / "agent-token"
    token.write_text("hunter2-secret\n", encoding="utf-8")
    environ = _agent_env(
        tmp_path, PI_AGENT_RUNTIME_URL="http://127.0.0.1:8002", AGENT_RUNTIME_TOKEN_FILE=str(token)
    )
    proxied = _view(capsys, tmp_path, environ, ConfigOptions(home="home"))["capabilities"]
    assert proxied["agent_runtime"]["available"] is True
    assert proxied["mcp"] == {"available": True, "reason": None}

    direct = _view(capsys, tmp_path, environ, ConfigOptions(home="home", proxy=False))
    assert direct["capabilities"]["agent_runtime"]["available"] is True
    assert direct["capabilities"]["mcp"]["available"] is False
    assert "proxy" in direct["capabilities"]["mcp"]["reason"]

    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="home"))
    assert status == 0
    assert report["errors"] == report["warnings"] == []


@pytest.mark.parametrize(
    "url", ["agent-runtime:8002", "ftp://h:1", "http://", "http://h:99999", "http://h:1/runtime"]
)
def test_an_unusable_agent_runtime_url_is_an_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, url: str
) -> None:
    environ = _agent_env(tmp_path, PI_AGENT_RUNTIME_URL=url, AGENT_RUNTIME_TOKEN="hunter2-secret")
    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="home"))
    assert status == 1
    assert _codes(report, "errors") == ["agent-runtime-url"]
    assert "PI_AGENT_RUNTIME_URL" in report["errors"][0]["message"]


def test_agent_runtime_credentials_in_a_url_are_never_echoed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    environ = _agent_env(
        tmp_path,
        PI_AGENT_RUNTIME_URL="http://user:hunter2-secret@h:8002",
        AGENT_RUNTIME_TOKEN="x",
    )
    _validate_both_ways(tmp_path, environ, ConfigOptions(home="home"))
    captured = capsys.readouterr()
    assert "agent-runtime-url" in captured.out
    assert "hunter2-secret" not in captured.out + captured.err


def test_a_missing_agent_token_file_is_an_error_outside_a_container(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    environ = _agent_env(
        tmp_path,
        PI_AGENT_RUNTIME_URL="http://127.0.0.1:8002",
        AGENT_RUNTIME_TOKEN_FILE=str(tmp_path / "missing-token"),
    )
    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="home"))
    assert status == 1
    assert _codes(report, "errors") == ["agent-runtime-token-file"]

    # In a container the Agent Runtime creates the file on its first start.
    status, report = _validate(
        capsys, tmp_path, environ, ConfigOptions(external=True, ui=False), container=True
    )
    assert "agent-runtime-token-file" not in _codes(report, "errors")

    # An explicit token wins over the file, which is then never read.
    environ["AGENT_RUNTIME_TOKEN"] = SECRETS[0]
    status, report = _validate(capsys, tmp_path, environ, ConfigOptions(home="home"))
    assert status == 0


@pytest.mark.parametrize(
    ("extra", "named"),
    [
        ({"PI_AGENT_RUNTIME_URL": "http://127.0.0.1:8002"}, "PI_AGENT_RUNTIME_URL is set without"),
        ({"AGENT_RUNTIME_TOKEN": "hunter2-secret"}, "AGENT_RUNTIME_TOKEN is set without"),
        ({"AGENT_RUNTIME_TOKEN_FILE": "token"}, "AGENT_RUNTIME_TOKEN_FILE is set without"),
    ],
)
def test_half_an_agent_runtime_setup_is_a_warning(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, extra: dict[str, str], named: str
) -> None:
    (tmp_path / "token").write_text("hunter2-secret", encoding="utf-8")
    if "AGENT_RUNTIME_TOKEN_FILE" in extra:
        extra = {"AGENT_RUNTIME_TOKEN_FILE": str(tmp_path / "token")}
    status, report = _validate(
        capsys, tmp_path, _agent_env(tmp_path, **extra), ConfigOptions(home="home")
    )
    assert status == 0
    assert _codes(report, "warnings") == ["agent-runtime-credential"]
    assert named in report["warnings"][0]["message"]
    assert "hunter2-secret" not in json.dumps(report)


def _token_findings(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    token_file: str,
    *,
    container: bool = False,
    cwd: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    environ = _agent_env(
        tmp_path, PI_AGENT_RUNTIME_URL="http://127.0.0.1:8002", AGENT_RUNTIME_TOKEN_FILE=token_file
    )
    options = ConfigOptions(external=True, ui=False) if container else ConfigOptions(home="home")
    status = run_validate(
        options, as_json=True, environ=environ, cwd=cwd or tmp_path, container=container
    )
    return status, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda path: path.mkdir(), "not a regular file"),
        (lambda path: path.write_text("", encoding="utf-8"), "is empty"),
        (lambda path: path.write_text(" \n\t\n", encoding="utf-8"), "is empty"),
    ],
)
@pytest.mark.parametrize("container", [False, True])
def test_an_unusable_token_file_is_an_error_even_in_a_container(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, make: Any, reason: str, container: bool
) -> None:
    """Only a missing file is left to the Agent Runtime, which creates it on its first start."""
    make(tmp_path / "token")
    status, report = _token_findings(capsys, tmp_path, str(tmp_path / "token"), container=container)
    assert status == 1
    assert _codes(report, "errors") == ["agent-runtime-token-file"]
    assert reason in report["errors"][0]["message"]


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads anything")
def test_an_unreadable_token_file_is_an_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    token = tmp_path / "token"
    token.write_text(SECRETS[0], encoding="utf-8")
    token.chmod(0)
    try:
        status, report = _token_findings(capsys, tmp_path, str(token))
    finally:
        token.chmod(0o600)
    assert status == 1
    assert "cannot be read" in report["errors"][0]["message"]
    assert SECRETS[0] not in json.dumps(report)


def test_a_relative_token_file_is_read_against_the_callers_directory(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "token").write_text(SECRETS[0], encoding="utf-8")
    # The process runs elsewhere: only the caller's directory may decide.
    monkeypatch.chdir(tmp_path)

    status, report = _token_findings(capsys, tmp_path, "token", cwd=work)
    assert status == 0
    assert report["errors"] == report["warnings"] == []

    environ = _agent_env(
        tmp_path, PI_AGENT_RUNTIME_URL="http://127.0.0.1:8002", AGENT_RUNTIME_TOKEN_FILE="token"
    )
    assert run_view(ConfigOptions(home="home"), as_json=True, environ=environ, cwd=work) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["capabilities"]["agent_runtime"]["available"] is True
    assert view["capabilities"]["mcp"]["available"] is True

    status, report = _token_findings(capsys, tmp_path, "token", cwd=tmp_path)
    assert status == 1
    assert "names no file" in report["errors"][0]["message"]


def test_a_token_file_under_the_users_home_is_expanded(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "token").write_text(SECRETS[0], encoding="utf-8")
    status, report = _token_findings(capsys, tmp_path, "~/token")
    assert status == 0
    assert report["errors"] == report["warnings"] == []


@pytest.mark.parametrize("as_json", [True, False])
def test_a_token_file_of_an_unknown_user_is_an_error_without_a_traceback(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, as_json: bool
) -> None:
    environ = _agent_env(
        tmp_path,
        PI_AGENT_RUNTIME_URL="http://127.0.0.1:8002",
        AGENT_RUNTIME_TOKEN_FILE="~qdash-no-such-user-xyz/token",
    )
    for options in (ConfigOptions(home="home"), ConfigOptions(external=True, ui=False)):
        status = run_validate(
            options, as_json=as_json, environ=environ, cwd=tmp_path, container=False
        )
        captured = capsys.readouterr()
        assert status == 1
        assert "agent-runtime-token-file" in captured.out
        assert "unknown user" in captured.out
        assert "Traceback" not in captured.err
    assert run_view(ConfigOptions(home="home"), as_json=True, environ=environ, cwd=tmp_path) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["capabilities"]["agent_runtime"]["available"] is False


@pytest.mark.parametrize("container", [False, True])
def test_a_token_path_that_can_never_be_created_fails_even_in_a_container(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, container: bool
) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    (tmp_path / "file").write_text(SECRETS[0], encoding="utf-8")
    for token_file in (loop, tmp_path / "file" / "token"):
        status, report = _token_findings(capsys, tmp_path, str(token_file), container=container)
        assert status == 1, token_file
        assert _codes(report, "errors") == ["agent-runtime-token-file"]
        assert SECRETS[0] not in json.dumps(report)
