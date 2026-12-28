"""``qdash server dev-token``: which instances it serves, and what it sends where."""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs

import pytest
from typing_extensions import override

from qdash.cli import main as cli
from qdash.runtime.bootstrap import AdminCredentials, write_admin_credentials
from qdash.runtime.instance import InstanceLayout, InstanceState, instance_lock, write_state
from qdash.runtime.local.dev_token import DevTokenError, fetch_dev_token
from qdash.runtime.processes import ProcessRecord, process_started

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PASSWORD = "gener4ted&=pa55"  # noqa: S105 - a test value checked to stay hidden
TOKEN = "t0ken-of-the-admin"  # noqa: S105 - a test value


class _Api(HTTPServer):
    """Answers ``POST /api/auth/login`` and records the forms it receives."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.forms: list[tuple[str, dict[str, list[str]]]] = []
        self.status = 200
        self.body: Any = {
            "access_token": TOKEN,
            "token_type": "bearer",
            "user_id": "u",
            "username": "admin",
            "default_project_id": "p1",
        }


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        api = cast("_Api", self.server)
        form = self.rfile.read(int(self.headers["Content-Length"])).decode()
        api.forms.append((self.path, parse_qs(form)))
        payload = json.dumps(api.body).encode()
        self.send_response(api.status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    @override
    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def api() -> Iterator[_Api]:
    server = _Api()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def _write_state(layout: InstanceLayout, api: _Api, **changes: Any) -> None:
    pid = os.getpid()
    values: dict[str, Any] = {
        "mode": "local ephemeral",
        "home": str(layout.home),
        "ephemeral": True,
        "started_at": 1.0,
        "supervisor": ProcessRecord("Supervisor", pid, process_started(pid)),
        "ports": {"api": api.server_port},
        "dev": True,
        "host": "127.0.0.1",
        **changes,
    }
    write_state(layout.state_file, InstanceState(**values))


@pytest.fixture
def instance(layout: InstanceLayout, api: _Api) -> Iterator[InstanceLayout]:
    write_admin_credentials(layout.admin_credentials_file, AdminCredentials("admin", PASSWORD))
    _write_state(layout, api)
    with instance_lock(layout):
        yield layout


def test_the_token_is_the_only_output(
    instance: InstanceLayout, api: _Api, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["server", "dev-token", "--home", str(instance.home)]) == 0
    assert capsys.readouterr().out == f"{TOKEN}\n"
    assert api.forms == [("/api/auth/login", {"username": ["admin"], "password": [PASSWORD]})]


def test_json_adds_the_project_and_the_urls(
    instance: InstanceLayout, api: _Api, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["server", "dev-token", "--home", str(instance.home), "--json"]) == 0
    url = f"http://127.0.0.1:{api.server_port}"
    assert json.loads(capsys.readouterr().out) == {
        "access_token": TOKEN,
        "token_type": "bearer",
        "username": "admin",
        "project_id": "p1",
        "url": url,
        "api_url": f"{url}/api",
    }


def test_a_proxy_of_the_environment_never_gets_the_password(
    instance: InstanceLayout, api: _Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    assert fetch_dev_token(instance.home)["access_token"] == TOKEN


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"ephemeral": False}, "is persistent"),
        ({"dev": False}, "does not run with --dev"),
        ({"host": "0.0.0.0"}, "not only on loopback"),  # noqa: S104 - must be refused
        ({"host": "::"}, "not only on loopback"),
        ({"host": "192.0.2.10"}, "not only on loopback"),
        ({"host": ""}, "not only on loopback"),
        ({"host": None}, "does not record the interface"),
        ({"ready": False}, "still starting"),
        ({"supervisor": ProcessRecord("Supervisor", 0, None)}, "no QDash server is running"),
        ({"supervisor": ProcessRecord("Supervisor", os.getpid(), "then")}, "no QDash server"),
        ({"ports": {}}, "records no API port"),
    ],
)
def test_other_instances_are_refused_before_the_login_is_sent(
    instance: InstanceLayout,
    api: _Api,
    capsys: pytest.CaptureFixture[str],
    changes: dict[str, Any],
    reason: str,
) -> None:
    _write_state(instance, api, **changes)
    assert cli.main(["server", "dev-token", "--home", str(instance.home)]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert reason in err
    assert api.forms == []


def test_a_state_file_of_an_older_release_is_refused(instance: InstanceLayout, api: _Api) -> None:
    raw = json.loads(instance.state_file.read_text())
    for name in ("dev", "host", "ready"):
        del raw[name]
    instance.state_file.write_text(json.dumps(raw))
    with pytest.raises(DevTokenError, match="does not run with --dev"):
        fetch_dev_token(instance.home)


@pytest.mark.parametrize("name", ["dev", "ephemeral", "ready"])
@pytest.mark.parametrize("value", ["false", "true", 1, None])
def test_a_flag_that_is_no_boolean_is_refused(
    instance: InstanceLayout, api: _Api, name: str, value: object
) -> None:
    raw = json.loads(instance.state_file.read_text())
    instance.state_file.write_text(json.dumps({**raw, name: value}))
    with pytest.raises(DevTokenError, match="is corrupt"):
        fetch_dev_token(instance.home)
    assert api.forms == []


def test_a_state_file_without_a_host_is_refused(instance: InstanceLayout, api: _Api) -> None:
    raw = json.loads(instance.state_file.read_text())
    del raw["host"]
    instance.state_file.write_text(json.dumps(raw))
    with pytest.raises(DevTokenError, match="does not record the interface"):
        fetch_dev_token(instance.home)
    assert api.forms == []


def test_a_stopped_instance_is_refused(layout: InstanceLayout, api: _Api, tmp_path: Path) -> None:
    write_admin_credentials(layout.admin_credentials_file, AdminCredentials("admin", PASSWORD))
    _write_state(layout, api)
    with pytest.raises(DevTokenError, match="no QDash server is running"):
        fetch_dev_token(layout.home)
    with pytest.raises(DevTokenError, match="no QDash server is running"):
        fetch_dev_token(tmp_path / "nothing")
    assert api.forms == []


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [(401, {"detail": "no"}, "HTTP 401"), (200, {}, "unexpected"), (200, [], "unexpected")],
)
def test_a_rejected_login_does_not_show_the_password(
    instance: InstanceLayout, api: _Api, status: int, body: Any, reason: str
) -> None:
    api.status, api.body = status, body
    with pytest.raises(DevTokenError, match=reason) as exc:
        fetch_dev_token(instance.home)
    assert PASSWORD not in str(exc.value)


def test_an_instance_without_a_generated_admin_is_refused(instance: InstanceLayout) -> None:
    instance.admin_credentials_file.unlink()
    with pytest.raises(DevTokenError, match="no generated admin login"):
        fetch_dev_token(instance.home)
