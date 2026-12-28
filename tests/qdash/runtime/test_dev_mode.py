"""``qdash server start --dev``: one reloading API process that also watches editable plugins.

``--dev`` reloads on changes under ``src/qdash`` and the source directories of editable
installs that publish ``qdash.plugins`` entry points, refuses ``--workers``, lets the Vite
dev server's origin call the API, and prints hot-reload instructions in a source checkout.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qdash.cli import main as cli
from qdash.cli import server as cli_server
from qdash.runtime import server
from qdash.runtime.binaries import vite
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import runner as local
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.server import ServerOptions, ServerOptionsError
from qdash.runtime.supervisor import ServiceSpec


class FakeDistribution:
    def __init__(self, groups: list[str], direct_url: dict[str, Any] | None) -> None:
        self.entry_points = [SimpleNamespace(group=group) for group in groups]
        self._direct_url = direct_url

    def read_text(self, name: str) -> str | None:
        assert name == "direct_url.json"
        return None if self._direct_url is None else json.dumps(self._direct_url)


def _editable(path: Path) -> dict[str, Any]:
    return {"url": path.as_uri(), "dir_info": {"editable": True}}


@pytest.fixture
def plugin_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """An editable plugin with src/, one without, a wheel plugin, and an editable non-plugin."""
    with_src = tmp_path / "lab-plugin"
    (with_src / "src" / "lab_plugin").mkdir(parents=True)
    flat = tmp_path / "flat-plugin"
    (flat / "flat_plugin").mkdir(parents=True)
    library = tmp_path / "library"
    (library / "src").mkdir(parents=True)
    fakes = [
        FakeDistribution(["qdash.plugins"], _editable(with_src)),
        FakeDistribution(["qdash.plugins", "console_scripts"], _editable(flat)),
        FakeDistribution(["qdash.plugins"], {"url": "https://example.org/x.whl"}),
        FakeDistribution(["qdash.plugins"], None),
        FakeDistribution(["console_scripts"], _editable(library)),
        FakeDistribution(["qdash.plugins"], _editable(tmp_path / "deleted")),
    ]
    monkeypatch.setattr(server, "distributions", lambda: fakes)
    return {"with_src": with_src / "src", "flat": flat, "library": library}


def test_editable_plugin_sources_are_found_without_imports(
    plugin_projects: dict[str, Path],
) -> None:
    assert server.editable_plugin_dirs() == sorted(
        [plugin_projects["with_src"].resolve(), plugin_projects["flat"].resolve()]
    )


def test_dev_watches_qdash_and_editable_plugins(plugin_projects: dict[str, Path]) -> None:
    kwargs = server.uvicorn_options(ServerOptions(dev=True, port=6000))
    assert kwargs["reload"] is True
    assert "workers" not in kwargs
    watched = [Path(path) for path in kwargs["reload_dirs"]]
    assert server._QDASH_PACKAGE_DIR in watched
    assert plugin_projects["with_src"].resolve() in watched
    assert plugin_projects["library"].resolve() not in watched


def test_reload_alone_watches_only_qdash(plugin_projects: dict[str, Path]) -> None:
    kwargs = server.uvicorn_options(ServerOptions(reload=True, port=6000))
    assert kwargs["reload_dirs"] == [str(server._QDASH_PACKAGE_DIR)]


def test_nested_watch_directories_are_merged(tmp_path: Path) -> None:
    inner = tmp_path / "src" / "qdash"
    other = tmp_path / "plugin"
    assert server._outermost([inner, tmp_path / "src", other, other]) == [
        tmp_path / "src",
        other,
    ]


def test_the_real_environment_watches_the_checkout_sources() -> None:
    kwargs = server.uvicorn_options(ServerOptions(dev=True, port=6000))
    watched = [Path(path) for path in kwargs["reload_dirs"]]
    assert any(server._QDASH_PACKAGE_DIR.is_relative_to(path) for path in watched)


@pytest.mark.parametrize("workers", [2, 4])
def test_dev_refuses_more_workers(workers: int) -> None:
    with pytest.raises(ServerOptionsError, match="--dev runs a single"):
        server.validate_options(ServerOptions(dev=True, workers=workers))


def test_dev_lets_the_vite_dev_server_call_the_api() -> None:
    added = server.dev_cors_environment({})
    origins = json.loads(added["API_CORS_ORIGINS"])
    assert "http://localhost:5713" in origins
    assert "http://127.0.0.1:5713" in origins
    assert "http://localhost:5714" in origins
    assert server.dev_cors_environment({"API_CORS_ORIGINS": '["https://lab"]'}) == {}
    assert server.dev_cors_environment({"CLIENT_URL": "https://lab"}) == {}


def test_the_cors_origins_parse_as_settings() -> None:
    from qdash.config import Settings, resolve_api_cors_origins

    environment = server.dev_cors_environment({})
    settings = Settings(api_cors_origins=tuple(json.loads(environment["API_CORS_ORIGINS"])))
    assert "http://localhost:5713" in resolve_api_cors_origins(settings)


def test_dev_start_exports_the_cors_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("uvicorn.run", lambda _app, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(server, "resolve_ui_dir", lambda _options: None)
    for name in ("API_CORS_ORIGINS", "CLIENT_URL"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)

    server.start_server(ServerOptions(dev=True, port=6000, skip_migrations=True))

    assert "http://localhost:5713" in json.loads(os.environ["API_CORS_ORIGINS"])
    assert calls[0]["reload"] is True


def test_the_cli_passes_dev_to_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[ServerOptions] = []
    monkeypatch.setattr(server, "start_server", received.append)
    monkeypatch.setattr(cli_server, "_print_external_banner", lambda _options: None)

    assert cli.main(["server", "start", "--external", "--dev", "--no-banner"]) == 0
    assert received[0].dev is True


def test_the_cli_refuses_dev_with_workers(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["server", "start", "--external", "--dev", "--workers", "2"]) == 2
    assert "--dev runs a single" in capsys.readouterr().err


def test_demo_is_a_local_option(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["server", "start", "--external", "--demo"]) == 2
    assert "--demo cannot be combined with --external" in capsys.readouterr().err


def test_the_managed_api_child_runs_in_dev_mode(tmp_path: Path) -> None:
    argv = local_plan.api_argv(ServerOptions(dev=True), None, 15715)
    assert "--dev" in argv
    assert "--reload" not in argv


def test_hmr_hints_in_a_checkout(tmp_path: Path) -> None:
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "package.json").write_text("{}", encoding="utf-8")
    hints = local.dev_hints(ServerOptions(dev=True), "http://127.0.0.1:15715", tmp_path)
    text = "\n".join(hints)
    assert "API_URL=http://127.0.0.1:15715/api bun run --cwd ui dev" in text
    assert "http://localhost:5713" in text
    assert "editable plugin" in text


@pytest.mark.parametrize(
    ("options", "has_ui_project", "expect_hmr"),
    [
        (ServerOptions(dev=True), False, False),
        (ServerOptions(dev=True, ui=False), True, False),
        (ServerOptions(), True, None),
    ],
)
def test_hmr_hints_only_where_they_apply(
    tmp_path: Path, options: ServerOptions, has_ui_project: bool, expect_hmr: bool | None
) -> None:
    if has_ui_project:
        (tmp_path / "ui").mkdir()
        (tmp_path / "ui" / "package.json").write_text("{}", encoding="utf-8")
    hints = local.dev_hints(options, "http://127.0.0.1:1", tmp_path)
    if expect_hmr is None:
        assert hints == []
        return
    assert any("bun run" in hint for hint in hints) is expect_hmr


def test_hints_are_printed_without_bun_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.runtime.console import make_console

    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "package.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "checkout_root", lambda: tmp_path)
    monkeypatch.setenv("PATH", "")
    stream = io.StringIO()
    plan = Plan(
        layout=InstanceLayout(tmp_path / "home"),
        ports=Ports(api=15715, prefect=14200, mongo=17018),
        mongod=Path("/opt/mongodb/bin/mongod"),
        mongod_version="9.0.8",
        credentials=MongoCredentials("qdash-local", "secret"),
        ui_dir=None,
    )
    local.print_dev_hints(make_console(stream, colour=False), ServerOptions(dev=True), plan)
    assert "bun run --cwd ui dev" in stream.getvalue()
    assert LocalOptions().demo is False


@pytest.mark.parametrize(
    ("requested", "tty", "host", "ci", "shown"),
    [
        (True, True, "127.0.0.1", None, True),
        (False, True, "127.0.0.1", None, False),
        (True, False, "127.0.0.1", None, False),
        (True, True, "192.0.2.5", None, False),
        (True, True, "127.0.0.1", "true", False),
        (True, True, "127.0.0.1", "", False),
    ],
)
def test_temporary_login_visibility(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requested: bool,
    tty: bool,
    host: str,
    ci: str | None,
    shown: bool,
) -> None:
    from qdash.runtime.bootstrap import AdminCredentials, write_admin_credentials
    from qdash.runtime.console import make_console

    stream = io.StringIO()
    monkeypatch.setattr(stream, "isatty", lambda: tty)
    monkeypatch.delenv("CI", raising=False)
    if ci is not None:
        monkeypatch.setenv("CI", ci)
    monkeypatch.setenv("QDASH_ADMIN_PASSWORD", "operator-value")
    layout = InstanceLayout(tmp_path)
    write_admin_credentials(
        layout.admin_credentials_file, AdminCredentials("admin", "temporary-value")
    )
    local._show_dev_login(
        make_console(stream, colour=False),
        ServerOptions(dev=True, host=host),
        LocalOptions(ephemeral=True, show_login=requested),
        layout,
    )
    output = stream.getvalue()
    assert ("temporary-value" in output) is shown
    assert ("admin" in output) is shown
    assert "operator-value" not in output


def _checkout(root: Path) -> Path:
    (root / "ui").mkdir(parents=True)
    (root / "ui" / "package.json").write_text("{}", encoding="utf-8")
    return root


def _vite_plan(tmp_path: Path, *, checkout: Path | None) -> Plan:
    return Plan(
        layout=InstanceLayout(tmp_path / "home"),
        ports=Ports(api=15715, prefect=14200, mongo=17018, ui_dev=15713),
        mongod=Path("/opt/mongodb/bin/mongod"),
        mongod_version="9.0.8",
        credentials=MongoCredentials("qdash-local", "secret"),
        ui_dir=None,
        ui_checkout=checkout,
        bun="/opt/bun/bin/bun",
    )


@pytest.fixture
def no_cors_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("API_CORS_ORIGINS", "CLIENT_URL", "UI_DEV_PORT", "UI_PORT", "API_URL", "PORT"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


@pytest.mark.parametrize(
    ("options", "has_checkout", "expected"),
    [
        (ServerOptions(dev=True), True, True),
        (ServerOptions(dev=True, ui=True), True, True),
        (ServerOptions(dev=True), False, False),
        (ServerOptions(dev=True, ui=False), True, False),
        (ServerOptions(dev=True, ui_dir=Path("/ui/dist")), True, False),
        (ServerOptions(), True, False),
    ],
)
def test_dev_manages_vite_only_from_a_checkout_that_serves_a_ui(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    options: ServerOptions,
    has_checkout: bool,
    expected: bool,
) -> None:
    root = _checkout(tmp_path / "checkout")
    monkeypatch.setattr(server, "checkout_root", lambda: root if has_checkout else None)
    assert (vite.managed_ui_checkout(options) == root) is expected


def test_the_vite_step_runs_bun_on_the_chosen_port_against_this_api(
    tmp_path: Path, no_cors_env: None
) -> None:
    checkout = _checkout(tmp_path / "checkout")
    steps = local_plan.build_steps(
        _vite_plan(tmp_path, checkout=checkout), ServerOptions(dev=True), LocalOptions()
    )
    names = [step.name for step in steps]
    assert names[-3:] == ["QDash API/UI", "Vite dev server", "QDash worker"]
    vite = steps[names.index("Vite dev server")]
    assert isinstance(vite, ServiceSpec)
    assert vite.argv == [
        "/opt/bun/bin/bun", "run", "--cwd", str(checkout / "ui"), "dev",
        "--host", "127.0.0.1", "--port", "15713", "--strictPort",
    ]  # fmt: skip
    assert vite.env["API_URL"] == "http://127.0.0.1:15715/api"
    assert vite.env["UI_DEV_PORT"] == "15713"
    assert vite.env["QDASH_HOME"] == str(tmp_path / "home")
    assert "MONGO_INITDB_ROOT_PASSWORD" not in vite.env, "Vite never gets database credentials"
    assert vite.address == "http://127.0.0.1:15713"
    assert vite.log_name == "vite.log"

    api = steps[names.index("QDash API/UI")]
    assert "--no-ui" in api.argv, "the managed Vite serves the UI, the API only /api"
    origins = json.loads(api.env["API_CORS_ORIGINS"])
    assert "http://localhost:15713" in origins
    assert "http://127.0.0.1:15713" in origins
    assert "http://localhost:5713" not in origins, "only this worktree's Vite origin"
    assert api.env["UI_DEV_PORT"] == "15713"


def test_without_a_checkout_no_vite_step_runs(tmp_path: Path, no_cors_env: None) -> None:
    steps = local_plan.build_steps(
        _vite_plan(tmp_path, checkout=None), ServerOptions(dev=True), LocalOptions()
    )
    assert "Vite dev server" not in [step.name for step in steps]
    api = next(step for step in steps if step.name == "QDash API/UI")
    assert "--no-ui" not in api.argv
    assert "API_CORS_ORIGINS" not in api.env


@pytest.mark.parametrize("host", ["0.0.0.0", "::", ""])  # noqa: S104 - refused, never bound
def test_a_wildcard_host_is_refused_with_a_managed_vite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    root = _checkout(tmp_path / "checkout")
    monkeypatch.setattr(server, "checkout_root", lambda: root)
    with pytest.raises(ServerOptionsError, match=r"cannot use --host .*--no-ui or --ui-dir"):
        vite.validate_vite_options(ServerOptions(dev=True, host=host), None)
    assert vite.validate_vite_options(ServerOptions(dev=True, host=host, ui=False), None) is False
    ui_dir = ServerOptions(dev=True, host=host, ui_dir=Path("/ui/dist"))
    assert vite.validate_vite_options(ui_dir, None) is False
    assert vite.validate_vite_options(ServerOptions(dev=True, host="192.0.2.5"), 6000) is True


def test_a_wildcard_host_with_dev_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _checkout(tmp_path / "checkout")
    monkeypatch.setattr(server, "checkout_root", lambda: root)
    argv = ["server", "start", "--dev", "--no-proxy", "--ephemeral", "--host", "0.0.0.0"]  # noqa: S104
    assert cli.main(argv) == cli.EXIT_USAGE
    err = capsys.readouterr().err
    assert "cannot use --host 0.0.0.0" in err
    assert "--no-ui" in err


def test_a_lan_host_is_allowed_as_a_vite_origin(tmp_path: Path, no_cors_env: None) -> None:
    checkout = _checkout(tmp_path / "checkout")
    steps = local_plan.build_steps(
        _vite_plan(tmp_path, checkout=checkout), ServerOptions(dev=True, host="192.0.2.5"),
        LocalOptions(),
    )  # fmt: skip
    api = next(step for step in steps if step.name == "QDash API/UI")
    assert "http://192.0.2.5:15713" in json.loads(api.env["API_CORS_ORIGINS"])


def test_the_dev_cors_origins_follow_ui_dev_port() -> None:
    origins = json.loads(server.dev_cors_environment({"UI_DEV_PORT": "6013"})["API_CORS_ORIGINS"])
    assert "http://localhost:6013" in origins
    assert "http://localhost:5713" not in origins
    assert "http://localhost:5714" in origins


def test_a_managed_vite_origin_is_added_to_explicit_origins() -> None:
    explicit = {"API_CORS_ORIGINS": '["https://lab.example"]'}
    origins = json.loads(
        server.dev_cors_environment(explicit, ui_dev_port=15713)["API_CORS_ORIGINS"]
    )
    assert origins == ["http://localhost:15713", "http://127.0.0.1:15713", "https://lab.example"]
    client = server.dev_cors_environment({"CLIENT_URL": "https://lab"}, ui_dev_port=15713)
    assert json.loads(client["API_CORS_ORIGINS"])[-1] == "https://lab"
    assert server.dev_cors_environment({"API_CORS_ORIGINS": "not json"}, ui_dev_port=1) == {}


def test_a_missing_bun_is_an_actionable_error(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path / "checkout")
    with pytest.raises(vite.SupervisorError, match=r"bun is not on PATH.*--no-ui"):
        vite.check_vite_tools(checkout, {"PATH": str(tmp_path / "empty")})


def test_missing_ui_dependencies_are_an_actionable_error(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path / "checkout")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    bun = bin_dir / "bun"
    bun.write_text("#!/bin/sh\n", encoding="utf-8")
    bun.chmod(0o755)
    with pytest.raises(vite.SupervisorError, match="run `bun install` in"):
        vite.check_vite_tools(checkout, {"PATH": str(bin_dir)})
    (checkout / "node_modules").mkdir()
    assert vite.check_vite_tools(checkout, {"PATH": str(bin_dir)}) == str(bun)


def test_the_summary_shows_the_vite_web_ui_and_the_api() -> None:
    from qdash.runtime.instance import InstanceState
    from qdash.runtime.processes import ProcessRecord

    state = InstanceState(
        mode="ephemeral",
        home="/tmp/q",
        ephemeral=True,
        started_at=0.0,
        supervisor=ProcessRecord("Supervisor", 1, None),
        services=[
            ProcessRecord("QDash API/UI", 2, None, "http://127.0.0.1:15715"),
            ProcessRecord("Vite dev server", 3, None, "http://127.0.0.1:15713"),
        ],
        ports={"api": 15715, "prefect": 1, "mongo": 2, "ui_dev": 15713},
        ui=False,
    )
    endpoints = {e.service: e.address for e in local.summary_from_state(state).endpoints}
    assert endpoints == {
        "API": "http://127.0.0.1:15715/api",
        "Web UI (Vite, hot reload)": "http://127.0.0.1:15713",
    }


def test_hints_point_at_the_managed_vite_instead_of_a_command(tmp_path: Path) -> None:
    hints = local.dev_hints(
        ServerOptions(dev=True),
        "http://127.0.0.1:15715",
        _checkout(tmp_path),
        "http://127.0.0.1:15713",
    )
    text = "\n".join(hints)
    assert "open http://127.0.0.1:15713" in text
    assert "http://127.0.0.1:15715/api" in text
    assert "bun run" not in text
