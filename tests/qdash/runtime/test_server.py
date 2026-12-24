"""``qdash server start``: migrations first, then uvicorn on the installed API."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from qdash.runtime import server
from qdash.runtime.server import ServerOptions, ServerOptionsError


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Record the migration run and the ``uvicorn.run`` call, in order."""
    recorded: list[tuple[str, Any]] = []

    def run(app: str, **kwargs: Any) -> None:
        recorded.append(("uvicorn", (app, kwargs)))

    def migrations(*, dry_run: bool) -> dict[str, Any]:
        recorded.append(("migrations", dry_run))
        return {}

    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setattr(
        "qdash.dbmodel.migration.run_pending_migrations_from_environment", migrations
    )
    monkeypatch.delenv("API_PORT", raising=False)
    # start_server exports QDASH_UI_DIR; setenv first so the variable is restored.
    monkeypatch.setenv("QDASH_UI_DIR", "")
    monkeypatch.delenv("QDASH_UI_DIR")
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", Path("/nonexistent/qdash/web"))
    # A developer's built ui/dist must not change what these tests serve.
    monkeypatch.setattr(server, "checkout_ui_dir", lambda root=None: None)
    return recorded


@pytest.fixture
def built_ui(tmp_path: Path) -> Path:
    ui_dir = tmp_path / "dist"
    ui_dir.mkdir()
    (ui_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return ui_dir


def test_migrations_run_before_the_server(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions())
    assert [name for name, _ in calls] == ["migrations", "uvicorn"]
    assert calls[0] == ("migrations", False)


def test_skip_migrations(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions(skip_migrations=True))
    assert [name for name, _ in calls] == ["uvicorn"]


def test_defaults_bind_loopback_on_the_settings_port(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions(skip_migrations=True))
    app, kwargs = calls[0][1]
    assert app == "qdash.api.main:app"
    assert kwargs == {"host": "127.0.0.1", "port": 5715, "workers": 1}


def test_port_follows_api_port(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_PORT", "6000")
    server.start_server(ServerOptions(skip_migrations=True))
    assert calls[0][1][1]["port"] == 6000


def test_explicit_host_port_and_workers(calls: list[tuple[str, Any]]) -> None:
    options = ServerOptions(host="192.0.2.10", port=8080, workers=4, skip_migrations=True)
    server.start_server(options)
    assert calls[0][1][1] == {"host": "192.0.2.10", "port": 8080, "workers": 4}


def test_reload_watches_the_qdash_package_not_the_working_directory(
    calls: list[tuple[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    server.start_server(ServerOptions(reload=True, skip_migrations=True))
    kwargs = calls[0][1][1]
    assert kwargs["reload"] is True
    assert "workers" not in kwargs
    (watched,) = kwargs["reload_dirs"]
    assert (Path(watched) / "runtime" / "server.py").is_file()
    assert Path(watched) != tmp_path


@pytest.mark.parametrize(
    "options",
    [
        ServerOptions(reload=True, workers=2),
        ServerOptions(dev=True, workers=2),
        ServerOptions(workers=0),
        ServerOptions(port=0),
        ServerOptions(port=70000),
    ],
)
def test_invalid_options_fail_before_migrations(
    calls: list[tuple[str, Any]], options: ServerOptions
) -> None:
    with pytest.raises(ServerOptionsError):
        server.start_server(options)
    assert calls == []


def test_a_failed_migration_never_starts_the_server(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(*, dry_run: bool) -> dict[str, Any]:
        raise RuntimeError("migration failed")

    monkeypatch.setattr("qdash.dbmodel.migration.run_pending_migrations_from_environment", failing)
    with pytest.raises(RuntimeError, match="migration failed"):
        server.start_server(ServerOptions())
    assert calls == []


def test_without_a_built_ui_the_api_is_served_alone(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions(skip_migrations=True))
    app, kwargs = calls[0][1]
    assert app == "qdash.api.main:app"
    assert "factory" not in kwargs
    assert "QDASH_UI_DIR" not in os.environ


def test_a_bundled_ui_is_served_by_default(
    calls: list[tuple[str, Any]], built_ui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", built_ui)
    server.start_server(ServerOptions(skip_migrations=True))
    app, kwargs = calls[0][1]
    assert app == "qdash.runtime.web:create_web_app_from_environment"
    assert kwargs["factory"] is True
    assert os.environ["QDASH_UI_DIR"] == str(built_ui)


def test_ui_dir_is_served_and_exported_as_an_absolute_path(
    calls: list[tuple[str, Any]], built_ui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(built_ui.parent)
    server.start_server(ServerOptions(ui=True, ui_dir=Path("dist"), skip_migrations=True))
    assert calls[0][1][0] == server.WEB_APP_FACTORY
    assert os.environ["QDASH_UI_DIR"] == str(built_ui.resolve())


def test_no_ui_serves_the_api_even_with_a_bundled_ui(
    calls: list[tuple[str, Any]], built_ui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", built_ui)
    server.start_server(ServerOptions(ui=False, skip_migrations=True))
    assert calls[0][1][0] == "qdash.api.main:app"


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (ServerOptions(ui=True), "--ui needs a built UI"),
        (ServerOptions(ui_dir=Path("/nonexistent/dist")), "holds no built UI"),
        (ServerOptions(ui=False, ui_dir=Path("/nonexistent/dist")), "--no-ui"),
    ],
)
def test_ui_errors_fail_before_migrations(
    calls: list[tuple[str, Any]], options: ServerOptions, message: str
) -> None:
    with pytest.raises(ServerOptionsError, match=message):
        server.start_server(options)
    assert calls == []


def test_a_ui_dir_whose_index_escapes_is_refused(
    calls: list[tuple[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "secret.html").write_text("secret", encoding="utf-8")
    ui_dir = tmp_path / "dist"
    ui_dir.mkdir()
    (ui_dir / "index.html").symlink_to(tmp_path / "secret.html")
    with pytest.raises(ServerOptionsError, match="holds no built UI"):
        server.start_server(ServerOptions(ui_dir=ui_dir, skip_migrations=True))
    assert calls == []
