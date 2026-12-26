"""Local dev reloads follow the active configuration and wait for the instance's own runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from qdash.runtime import dev_reload, server

API_URL = "http://127.0.0.1:14200/api"


def test_api_watches_the_selected_yaml_layers_only_in_dev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "config"
    override = tmp_path / "config.d"
    roots = [base / "app", base / "domain", base / "agent", override]
    for directory in [*roots, base / "qubex-config"]:
        directory.mkdir(parents=True)
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(base))
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(override))
    monkeypatch.setattr(server, "editable_plugin_dirs", list)
    options = server.uvicorn_options(server.ServerOptions(dev=True, port=5700))
    assert set(map(Path, options["reload_dirs"])) == {server._QDASH_PACKAGE_DIR, *roots}
    assert set(options["reload_includes"]) == {"*.yml", "*.yaml"}
    assert "reload_includes" not in server.uvicorn_options(
        server.ServerOptions(reload=True, port=5700)
    )


def test_worker_coalesces_edits_and_defers_until_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dev_reload, "PACKAGE", tmp_path)
    monkeypatch.setattr(dev_reload, "POLL_INTERVAL", 0)
    config = tmp_path / "config"
    app = config / "app"
    app.mkdir(parents=True)
    env = {"QDASH_CONFIG_DIR": str(config), "PREFECT_API_URL": API_URL}
    watch = dev_reload.WorkerReload(env)
    idle = iter([False, False, True, True, True])
    monkeypatch.setattr(dev_reload, "_idle", lambda url, csrf: next(idle))
    notices: list[str] = []
    (app / "settings.yaml.tmp").touch()
    (config / "qubex-config").mkdir()
    (config / "qubex-config" / "calibration.yaml").touch()
    (config / "agent").mkdir()
    (config / "agent" / "chat.yaml").touch()
    assert not watch(notices.append)
    assert not notices
    target = app / "settings.yaml"
    target.touch()
    assert not watch(notices.append)
    target.write_text("new: value")
    assert not watch(notices.append)
    assert not watch(notices.append)
    assert not watch(notices.append)
    assert watch(notices.append)
    assert len(notices) == 1
    assert not watch(notices.append)
    target.unlink()
    assert not watch(notices.append)
    assert watch(notices.append)
    (tmp_path / "workflow").mkdir()
    (tmp_path / "workflow" / "start_worker.py").touch()
    assert not watch(notices.append)
    assert watch(notices.append)


@pytest.mark.parametrize(("result", "idle"), [(0, True), (1, False), (False, False), (None, False)])
def test_prefect_probe_includes_csrf_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, result: int | None, idle: bool
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert str(request.url) == f"{API_URL}/csrf-token?client=dev"
            return httpx.Response(200, json={"token": "test-value"})
        assert str(request.url) == f"{API_URL}/flow_runs/count"
        assert request.headers["Prefect-Csrf-Client"] == "dev"
        assert request.headers["Prefect-Csrf-Token"] == "test-value"
        states = json.loads(request.content)["flow_runs"]["state"]["type"]["any_"]
        assert {"RUNNING", "PENDING", "PAUSED", "CANCELLING"} <= set(states)
        if result is None:
            raise httpx.ReadTimeout("unavailable")
        return httpx.Response(200, json=result)

    client = httpx.Client

    def mock_client(**kwargs: Any) -> httpx.Client:
        return client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(httpx, "Client", mock_client)
    assert dev_reload._idle(API_URL, "dev") is idle
