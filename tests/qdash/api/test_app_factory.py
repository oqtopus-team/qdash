"""Tests for the FastAPI application factory."""

from copy import deepcopy
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from qdash.api.app import create_app, factory
from qdash.api.app.factory import _add_component_models
from qdash.config import Settings
from qdash.datamodel.calibration_pipeline import CalibrationPipelineSpec
from qdash.plugin_sdk import ServicesUnavailableError, get_services
from qdash.plugin_sdk.runtime import clear_services, install_services
from qdash.repository.plugin_services import ServerServices

# Module-scoped fixtures are built once per worker, so pytest-xdist's loadgroup keeps
# this module's tests on one worker.
pytestmark = pytest.mark.xdist_group("app_factory")


def _settings() -> Settings:
    return Settings.model_construct(
        env="production",
        client_url="",
        api_cors_origins=(),
        prefect_api_url="http://prefect.example.com",
        postgres_data_path="/tmp/postgres",
        mongo_data_path="/tmp/mongo",
        calib_data_path="/tmp/calib",
    )


@pytest.fixture(scope="module")
def shared_app() -> FastAPI:
    """One app for the read-only OpenAPI checks, since generating the schema is slow."""
    return create_app(settings=_settings())


@pytest.fixture(scope="module")
def openapi_schema(shared_app: FastAPI) -> dict[str, Any]:
    return shared_app.openapi()


def test_create_app_accepts_settings_for_cors_origins() -> None:
    settings = Settings.model_construct(
        env="production",
        client_url="",
        api_cors_origins=("https://app.example.com",),
        prefect_api_url="http://prefect.example.com",
        postgres_data_path="/tmp/postgres",
        mongo_data_path="/tmp/mongo",
        calib_data_path="/tmp/calib",
    )

    app = create_app(settings=settings)

    cors_middleware = next(
        middleware
        for middleware in app.user_middleware
        if cast("Any", middleware.cls) is CORSMiddleware
    )
    assert cors_middleware.kwargs["allow_origins"] == ["https://app.example.com"]


def test_create_app_installs_server_services_for_plugins() -> None:
    try:
        previous = get_services()
    except ServicesUnavailableError:
        previous = None
    clear_services()
    try:
        create_app(settings=_settings())

        assert isinstance(get_services(), ServerServices)
    finally:
        if previous is None:
            clear_services()
        else:
            install_services(previous)


def test_create_app_applies_api_metadata(
    shared_app: FastAPI, openapi_schema: dict[str, Any]
) -> None:
    assert shared_app.title == "QDash API"
    assert openapi_schema["info"]["license"]["name"] == "Apache 2.0"
    assert "/agent-sessions" in openapi_schema["paths"]
    assert openapi_schema["components"]["schemas"]
    assert openapi_schema["components"]["securitySchemes"] == {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "description": "Bearer token authentication. Use the access_token from login response.",
        }
    }
    assert "security" not in openapi_schema
    assert shared_app.openapi() is openapi_schema

    # Regenerating the schema must preserve security metadata without duplication.
    shared_app.openapi_schema = None
    try:
        assert shared_app.openapi() == openapi_schema
    finally:
        # Restore the cached schema the other tests in this module share.
        shared_app.openapi_schema = openapi_schema


def test_only_authenticated_operations_require_the_bearer_token(
    openapi_schema: dict[str, Any],
) -> None:
    paths = openapi_schema["paths"]

    assert "security" not in paths["/auth/login"]["post"]
    assert paths["/auth/me"]["get"]["security"] == [{"BearerAuth": []}]
    assert paths["/chips"]["get"]["security"] == [{"BearerAuth": []}]


def test_openapi_publishes_the_pipeline_spec_without_changing_routes(
    openapi_schema: dict[str, Any],
) -> None:
    schemas = openapi_schema["components"]["schemas"]

    spec = schemas["CalibrationPipelineSpec"]
    assert spec["properties"]["steps"]["items"]["discriminator"]["propertyName"] == "type"
    assert {"OneQubitStep", "TwoQubitStep"} <= set(schemas)
    assert "CustomOneQubitStep" not in schemas
    assert "PipelineTargets" in schemas
    # Requests keep a plain object, so the validate route still reports problems itself.
    assert schemas["ValidatePipelineRequest"]["properties"]["spec"]["type"] == "object"


def test_openapi_publishes_optional_list_queries_as_plain_arrays(
    openapi_schema: dict[str, Any],
) -> None:
    paths = openapi_schema["paths"]

    def query(path: str, name: str) -> dict[str, Any]:
        parameters = paths[path]["get"]["parameters"]
        return next(p for p in parameters if p["name"] == name)

    status = query("/agent-sessions", "status")
    assert status["required"] is False
    assert status["schema"]["type"] == "array"
    assert status["schema"]["items"] == {"$ref": "#/components/schemas/AgentSessionStatus"}
    assert "anyOf" not in status["schema"]
    assert status["schema"]["description"] == "Only sessions in these statuses"
    for path, name in [
        ("/calibration-sessions", "status"),
        ("/calibration-sessions", "origin"),
        ("/chips/{chip_id}/qubits", "qids"),
        ("/provenance/changes", "parameter_names"),
        ("/provenance/degradation-trends", "parameter_names"),
    ]:
        assert query(path, name)["schema"]["type"] == "array", (path, name)
    # A scalar that may be null keeps its null branch.
    chip_id = query("/agent-sessions", "chip_id")
    assert {"type": "null"} in chip_id["schema"]["anyOf"]


def test_plain_optional_query_arrays_leaves_other_schemas_alone() -> None:
    nullable_list = {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]}
    schema: dict[str, Any] = {
        "paths": {
            "/x": {
                "get": {
                    "parameters": [
                        {
                            "name": "required",
                            "in": "query",
                            "required": True,
                            "schema": deepcopy(nullable_list),
                        },
                        {"name": "header", "in": "header", "schema": deepcopy(nullable_list)},
                        {
                            "name": "defaulted",
                            "in": "query",
                            "schema": {**deepcopy(nullable_list), "default": ["a"]},
                        },
                        {
                            "name": "mixed",
                            "in": "query",
                            "schema": {"anyOf": [{"type": "array"}, {"type": "string"}]},
                        },
                        {
                            "name": "list",
                            "in": "query",
                            "schema": {**deepcopy(nullable_list), "title": "L"},
                        },
                    ]
                }
            }
        }
    }
    original = deepcopy(schema)

    factory._plain_optional_query_arrays(schema)

    parameters = schema["paths"]["/x"]["get"]["parameters"]
    assert parameters[:4] == original["paths"]["/x"]["get"]["parameters"][:4]
    assert parameters[4]["schema"] == {"type": "array", "items": {"type": "string"}, "title": "L"}


def test_component_models_refuse_to_replace_another_model() -> None:
    schema: dict[str, Any] = {"components": {"schemas": {"TaskCall": {"type": "string"}}}}

    with pytest.raises(RuntimeError, match="TaskCall"):
        _add_component_models(schema, (CalibrationPipelineSpec,))


def test_a_failed_schema_transformation_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_schema: dict[str, Any]) -> None:
        raise RuntimeError("transformation failed")

    normalize = factory._plain_optional_query_arrays
    monkeypatch.setattr(factory, "_plain_optional_query_arrays", fail)
    app = create_app(settings=_settings())

    with pytest.raises(RuntimeError, match="transformation failed"):
        app.openapi()
    assert app.openapi_schema is None
    with pytest.raises(RuntimeError, match="transformation failed"):
        app.openapi()

    # Without the failure the transformed schema is cached as usual.
    monkeypatch.setattr(factory, "_plain_optional_query_arrays", normalize)
    schema = app.openapi()
    assert "PipelineTargets" in schema["components"]["schemas"]
    assert app.openapi() is schema
