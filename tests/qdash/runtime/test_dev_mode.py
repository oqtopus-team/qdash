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

from qdash.runtime import cli, local, server
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local import LocalOptions, Plan, Ports
from qdash.runtime.local_mongo import MongoCredentials
from qdash.runtime.server import ServerOptions, ServerOptionsError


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
    monkeypatch.setattr(cli, "_print_external_banner", lambda _options: None)

    assert cli.main(["server", "start", "--external", "--dev", "--no-banner"]) == 0
    assert received[0].dev is True


def test_the_cli_refuses_dev_with_workers(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["server", "start", "--external", "--dev", "--workers", "2"]) == 2
    assert "--dev runs a single" in capsys.readouterr().err


def test_demo_is_a_local_option(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["server", "start", "--external", "--demo"]) == 2
    assert "--demo cannot be combined with --external" in capsys.readouterr().err


def test_the_managed_api_child_runs_in_dev_mode(tmp_path: Path) -> None:
    argv = local.api_argv(ServerOptions(dev=True), None, 15715)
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
