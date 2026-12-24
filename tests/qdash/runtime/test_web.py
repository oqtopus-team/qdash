"""``qdash.runtime.web``: the built UI and the API from one origin, routed like Caddy."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from qdash.runtime import web
from qdash.runtime.web import UIDirectoryError, WebApp, create_web_app, runtime_config_script

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterator
    from pathlib import Path

INDEX = "<!doctype html><title>QDash</title>"
ASSET = "console.log('qdash');"


@pytest.fixture
def ui_dir(tmp_path: Path) -> Path:
    """A built UI next to a secret the server must never serve."""
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(INDEX, encoding="utf-8")
    (root / "assets" / "index-abc123.js").write_text(ASSET, encoding="utf-8")
    (root / "assets" / "index-abc123.css").write_text("body{}", encoding="utf-8")
    (root / "favicon.png").write_bytes(b"\x89PNG\r\n")
    return root


def _api_app() -> FastAPI:
    """A stand-in API with the real one's ``/api`` root path."""
    api = FastAPI()
    api.root_path = "/api"

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/items/")
    def items() -> list[int]:
        return [1]

    @api.get("/stream")
    def stream() -> StreamingResponse:
        def events() -> Iterator[str]:
            yield "data: one\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    return api


@pytest.fixture
def client(ui_dir: Path) -> TestClient:
    return TestClient(WebApp(_api_app(), ui_dir, environ={}), follow_redirects=False)


def _snapshot(root: Path) -> dict[str, float]:
    return {str(path): path.stat().st_mtime for path in root.rglob("*")}


def test_runtime_config_matches_the_entrypoint_script(client: TestClient) -> None:
    response = client.get("/runtime-config.js")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/javascript; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert response.text == (
        'window.__QDASH_CONFIG__ = {"env":"","defaultTheme":"light","apiUrl":"/api",'
        '"timezone":""};\n'
    )


def test_runtime_config_reads_the_deployment_variables() -> None:
    script = runtime_config_script(
        {"ENV": "prod", "NEXT_PUBLIC_DEFAULT_THEME": "dark", "TIMEZONE": "Asia/Tokyo"}
    )
    prefix, _, rest = script.partition(" = ")
    assert prefix == "window.__QDASH_CONFIG__"
    assert json.loads(rest.removesuffix(";\n")) == {
        "env": "prod",
        "defaultTheme": "dark",
        "apiUrl": "/api",
        "timezone": "Asia/Tokyo",
    }
    assert '"defaultTheme":"nord"' in runtime_config_script(
        {"DEFAULT_THEME": "nord", "NEXT_PUBLIC_DEFAULT_THEME": "dark"}
    )


def test_runtime_config_escapes_every_value() -> None:
    hostile = '"};alert(1);//\\\n</script>'
    script = runtime_config_script({"ENV": hostile, "API_URL": "https://elsewhere"})
    body = script.removeprefix("window.__QDASH_CONFIG__ = ").removesuffix(";\n")
    assert "\n" not in body
    config = json.loads(body)
    assert config["env"] == hostile
    assert config["apiUrl"] == "/api", "the native server is always the API's origin"


def test_api_paths_reach_the_api(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    # FastAPI answers HEAD on a GET route with 405; the app page never stands in for it.
    assert client.head("/api/health").status_code == 405


def test_api_errors_and_redirects_stay_the_apis(client: TestClient) -> None:
    missing = client.get("/api/nonexistent")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Not Found"}
    assert client.get("/api").status_code == 404
    redirect = client.get("/api/items")
    assert redirect.status_code == 307
    assert redirect.headers["location"].endswith("/api/items/")
    assert client.post("/api/health").status_code == 405


def test_api_streams_pass_through(client: TestClient) -> None:
    response = client.get("/api/stream")
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == "data: one\n\n"


def test_the_real_api_is_mounted_with_its_root_path(ui_dir: Path) -> None:
    client = TestClient(create_web_app(ui_dir))
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    missing = client.get("/api/definitely-missing")
    assert missing.status_code == 404
    assert INDEX not in missing.text


def test_assets_are_cached_for_good(client: TestClient) -> None:
    response = client.get("/assets/index-abc123.js")
    assert response.status_code == 200
    assert response.text == ASSET
    assert "javascript" in response.headers["content-type"]
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    css = client.get("/assets/index-abc123.css")
    assert css.headers["content-type"].startswith("text/css")


@pytest.mark.parametrize("path", ["/assets/missing.js", "/assets/nested/old-chunk.js"])
def test_a_missing_asset_is_not_the_app_page(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 404
    assert INDEX not in response.text


def test_other_build_files_are_served(client: TestClient) -> None:
    response = client.get("/favicon.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert "immutable" not in response.headers.get("cache-control", "")


@pytest.mark.parametrize("path", ["/prefect", "/prefect/api/health", "/mcp", "/mcp/sse"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_proxied_services_are_unavailable(client: TestClient, path: str, method: str) -> None:
    response = client.request(method, path)
    assert response.status_code == 503
    assert "not available from `qdash server start`" in response.json()["detail"]
    assert INDEX not in response.text


@pytest.mark.parametrize(
    "path", ["/", "/index.html", "/chip", "/execution/123", "/assets", "/prefecture"]
)
def test_pages_are_the_app_page_never_cached(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"


def test_head_on_a_page_sends_no_body(client: TestClient) -> None:
    response = client.head("/chip")
    assert response.status_code == 200
    assert response.content == b""


def test_other_methods_outside_the_api_are_not_allowed(client: TestClient) -> None:
    response = client.post("/chip")
    assert response.status_code == 405
    assert response.headers["allow"] == "GET, HEAD"


@pytest.mark.parametrize(
    ("path", "location", "status"),
    [
        ("/files?a=1", "/config?a=1", 308),
        ("/task-knowledge", "/knowledge", 308),
        ("/knowledge/files", "/knowledge", 307),
        ("/task-knowledge/rabi.v2", "/knowledge/rabi.v2", 308),
    ],
)
def test_renamed_pages_redirect_like_caddy(
    client: TestClient, path: str, location: str, status: int
) -> None:
    response = client.get(path)
    assert response.status_code == status
    assert response.headers["location"] == location


@pytest.mark.parametrize(
    "path",
    [
        "/../secret.txt",
        "/assets/../../secret.txt",
        "/%2e%2e/secret.txt",
        "/assets/%2e%2e/%2e%2e/secret.txt",
        "/..%2fsecret.txt",
        "/..%5csecret.txt",
    ],
)
def test_path_traversal_never_leaves_the_ui_directory(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert "secret" not in response.text
    assert response.status_code in {200, 404}


@pytest.mark.parametrize("path", ["/../secret.txt", "/assets/../../secret.txt", "/a\x00b"])
def test_raw_traversal_paths_are_not_found(ui_dir: Path, path: str) -> None:
    app = WebApp(_api_app(), ui_dir, environ={})
    assert app.respond("GET", path).status_code == 404


def test_a_symlink_out_of_the_ui_directory_is_not_followed(ui_dir: Path) -> None:
    (ui_dir / "leak.txt").symlink_to(ui_dir.parent / "secret.txt")
    client = TestClient(WebApp(_api_app(), ui_dir, environ={}))
    response = client.get("/leak.txt")
    assert "secret" not in response.text


def test_an_index_symlink_out_of_the_ui_directory_is_refused(ui_dir: Path) -> None:
    (ui_dir / "index.html").unlink()
    (ui_dir / "index.html").symlink_to(ui_dir.parent / "secret.txt")
    with pytest.raises(UIDirectoryError, match="outside"):
        WebApp(_api_app(), ui_dir, environ={})
    assert not web.has_built_ui(ui_dir)


@pytest.mark.parametrize("path", ["/", "/chip", "/index.html", "/execution/123"])
def test_an_index_replaced_by_an_escaping_symlink_never_leaks(ui_dir: Path, path: str) -> None:
    client = TestClient(WebApp(_api_app(), ui_dir, environ={}))
    (ui_dir / "index.html").unlink()
    (ui_dir / "index.html").symlink_to(ui_dir.parent / "secret.txt")
    response = client.get(path)
    assert response.status_code == 404
    assert "secret" not in response.text


def test_an_index_symlink_inside_the_ui_directory_is_served(ui_dir: Path) -> None:
    (ui_dir / "app.html").write_text(INDEX, encoding="utf-8")
    (ui_dir / "index.html").unlink()
    (ui_dir / "index.html").symlink_to(ui_dir / "app.html")
    client = TestClient(WebApp(_api_app(), ui_dir, environ={}))
    for path in ("/", "/chip", "/index.html"):
        response = client.get(path)
        assert response.text == INDEX
        assert response.headers["cache-control"] == "no-store"


def test_serving_writes_nothing(ui_dir: Path, client: TestClient) -> None:
    before = _snapshot(ui_dir)
    package_before = _snapshot(web.WEB_DIR.parent / "runtime")
    for path in ("/", "/runtime-config.js", "/assets/index-abc123.js", "/chip", "/api/health"):
        client.get(path)
    assert _snapshot(ui_dir) == before
    assert _snapshot(web.WEB_DIR.parent / "runtime") == package_before


def test_websockets_outside_the_api_are_rejected(client: TestClient) -> None:
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/chip"):
        pass


def test_lifespan_is_the_apis(ui_dir: Path) -> None:
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        events.append("startup")
        yield
        events.append("shutdown")

    api = FastAPI(lifespan=lifespan)
    with TestClient(WebApp(api, ui_dir, environ={})):
        assert events == ["startup"]
    assert events == ["startup", "shutdown"]


def test_a_directory_without_a_build_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UIDirectoryError, match=r"index\.html"):
        WebApp(_api_app(), tmp_path, environ={})


def test_the_factory_reads_the_ui_directory_from_the_environment(
    ui_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = _api_app()
    monkeypatch.setenv(web.UI_DIR_ENV, str(ui_dir))
    monkeypatch.setattr("qdash.api.app.create_app", lambda: api)
    app = web.create_web_app_from_environment()
    assert app.ui_dir == ui_dir.resolve()
    assert app.api_app is api
