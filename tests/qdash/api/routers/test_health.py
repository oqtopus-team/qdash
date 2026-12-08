"""Tests for the unauthenticated liveness probe."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from qdash.api.app import create_app
from qdash.config import Settings


def _app() -> FastAPI:
    settings = Settings.model_construct(
        env="production",
        client_url="",
        api_cors_origins=(),
        prefect_api_url="http://prefect.example.com",
        postgres_data_path="/tmp/postgres",
        mongo_data_path="/tmp/mongo",
        calib_data_path="/tmp/calib",
    )
    return create_app(settings=settings)


def test_health_answers_without_authentication() -> None:
    # Not entered as a context manager: the probe must answer without the lifespan's database.
    client = TestClient(_app())

    # The container probe calls the server directly; Caddy forwards /api/health.
    for path in ("/health", "/api/health"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.json() == {"status": "ok"}


def test_health_is_left_out_of_the_openapi_document() -> None:
    schema = _app().openapi()

    assert "/health" not in schema["paths"]
    assert not any(tag.get("name") == "health" for tag in schema.get("tags", []))
