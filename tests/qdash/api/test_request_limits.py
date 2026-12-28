"""Request body, form, and concurrency limits configured on the QDash API."""

import asyncio
import inspect
from types import SimpleNamespace
from typing import Any, get_args

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qdash.api.app.router_registry import PROTECTED_ROUTERS, PUBLIC_ROUTERS
from qdash.api.dependencies import get_forum_service
from qdash.api.dependencies.concurrency import HEAVY_RENDER_MAX_CONCURRENCY, HeavyRenderSlot
from qdash.api.lib.auth import bearer_scheme, get_current_active_user
from qdash.api.lib.project import get_project_context
from qdash.api.lib.request_limits import (
    BULK_USER_IMPORT_MAX_BODY_BYTES,
    DEFAULT_MAX_BODY_BYTES,
    FORM_MAX_FIELDS,
    FORM_MAX_FILES,
    FORM_MAX_PART_BYTES,
    MULTIPART_OVERHEAD_BYTES,
)
from qdash.api.lib.sse import ClosingStreamingResponse
from qdash.api.routers import chip, file, metrics
from qdash.api.services.forum.media import MAX_IMAGE_SIZE
from qdash.api.services.knowledge_draft_service import MAX_ZIP_BYTES
from qdash.api.services.project_import.archive import MAX_ARCHIVE_BYTES

MIB = 1024 * 1024


def _app(client: TestClient) -> FastAPI:
    app = client.app
    assert isinstance(app, FastAPI)
    return app


def test_app_sets_default_body_and_form_limits(test_client: TestClient) -> None:
    router = _app(test_client).router

    assert router.max_body_size == DEFAULT_MAX_BODY_BYTES
    assert router.form_limits == {
        "max_fields": FORM_MAX_FIELDS,
        "max_files": FORM_MAX_FILES,
        "max_part_size": FORM_MAX_PART_BYTES,
    }


def test_default_body_limit_refuses_an_oversized_json_body(test_client: TestClient) -> None:
    response = test_client.post(
        "/auth/login",
        content=b"x" * (DEFAULT_MAX_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 413


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("/forum/upload-image", MAX_IMAGE_SIZE + MULTIPART_OVERHEAD_BYTES),
        ("/evaluations/knowledge-drafts", MAX_ZIP_BYTES + MULTIPART_OVERHEAD_BYTES),
        (
            "/projects/dst/imports/archive/preview",
            MAX_ARCHIVE_BYTES + MULTIPART_OVERHEAD_BYTES,
        ),
        ("/admin/users/bulk-import", BULK_USER_IMPORT_MAX_BODY_BYTES),
    ],
)
def test_upload_routes_refuse_bodies_over_their_limit_before_the_handler(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str, limit: int
) -> None:
    calls: list[str] = []

    async def _fail_read(*_args: Any, **_kwargs: Any) -> bytes:
        calls.append(path)
        return b""

    monkeypatch.setattr("fastapi.UploadFile.read", _fail_read)

    response = test_client.post(
        path,
        files={"file": ("upload.bin", b"x" * (limit + 1), "application/octet-stream")},
    )

    assert response.status_code == 413
    assert calls == []


def test_knowledge_draft_route_accepts_more_than_the_app_default(
    test_client: TestClient,
) -> None:
    """A route limit above the app default replaces it instead of being capped by it."""
    response = test_client.post(
        "/evaluations/knowledge-drafts",
        files={"file": ("draft.zip", b"x" * (DEFAULT_MAX_BODY_BYTES + MIB), "application/zip")},
    )

    # Without credentials the request is refused by auth, not by the body limit.
    assert response.status_code == 401


def test_heavy_render_slot_is_limited_and_shared() -> None:
    depends = get_args(HeavyRenderSlot)[1]

    assert depends.max_concurrency == HEAVY_RENDER_MAX_CONCURRENCY
    assert depends.scope == "function"
    for route_function in (
        metrics.download_metrics_pdf,
        chip.reanalyze_resonator_spectroscopy,
        chip.reanalyze_qubit_spectroscopy,
    ):
        annotations = inspect.get_annotations(route_function, eval_str=True)
        assert annotations["_render_slot"] is HeavyRenderSlot


def test_heavy_render_slot_caps_concurrent_requests() -> None:
    app = FastAPI()
    active = 0
    peak = 0

    @app.get("/render")
    async def render(_slot: HeavyRenderSlot) -> dict[str, int]:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return {"peak": peak}

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                *(client.get("/render") for _ in range(HEAVY_RENDER_MAX_CONCURRENCY * 3))
            )
        assert all(response.status_code == 200 for response in responses)

    asyncio.run(_run())

    assert peak == HEAVY_RENDER_MAX_CONCURRENCY


def test_forum_ai_reply_stream_closes_its_generator(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SSE route returns ClosingStreamingResponse so a disconnect runs generator cleanup."""
    captured: list[object] = []
    original_init = ClosingStreamingResponse.__init__

    def _capture(self: ClosingStreamingResponse, *args: Any, **kwargs: Any) -> None:
        captured.append(self)
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(ClosingStreamingResponse, "__init__", _capture)
    monkeypatch.setattr(
        "qdash.agent.config.load_agent_config",
        lambda: SimpleNamespace(enabled=False),
    )
    app = _app(test_client)
    for dependency in (
        get_current_active_user,
        get_project_context,
        get_forum_service,
        bearer_scheme,
    ):
        app.dependency_overrides[dependency] = object
    try:
        response = test_client.post(
            "/forum/posts/post-1/ai-reply/stream", json={"user_message": "hi"}
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert "Agent is not enabled" in response.text
    assert len(captured) == 1


def test_file_router_requires_authentication() -> None:
    assert any(registration.router is file.router for registration in PROTECTED_ROUTERS)
    assert not any(registration.router is file.router for registration in PUBLIC_ROUTERS)
