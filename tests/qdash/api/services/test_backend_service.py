"""Tests for the merged backend listing."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from qdash.api.services import backend_service as backend_service_module
from qdash.api.services.backend_service import BackendService
from qdash.common.config.loader import PluginsConfigError
from qdash.common.config.plugins import BackendDefinition, PluginsConfig
from qdash.plugin_sdk import BackendManifest

if TYPE_CHECKING:
    import pytest

    from qdash.repository.backend import MongoBackendRepository


class _FakeBackendRepository:
    def __init__(self, records: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.records = records or {}

    def list_by_project(self, project_id: str) -> list[dict[str, Any]]:
        return self.records.get(project_id, [])


def _service(records: dict[str, list[dict[str, Any]]] | None = None) -> BackendService:
    return BackendService(cast("MongoBackendRepository", _FakeBackendRepository(records)))


def _deployment(
    monkeypatch: pytest.MonkeyPatch,
    *,
    configured: dict[str, BackendDefinition],
    plugin_backends: list[str],
    default_backend: str,
    labels: dict[str, str] | None = None,
) -> None:
    """Serve ``configured`` as plugins.yaml and ``plugin_backends`` as enabled plugins."""
    config = PluginsConfig(default_backend=default_backend, backends=configured)
    available = list(configured) + [name for name in plugin_backends if name not in configured]
    specs = tuple((None, SimpleNamespace(name=name)) for name in plugin_backends)
    monkeypatch.setattr(backend_service_module, "load_plugins_config", lambda: config)
    monkeypatch.setattr(backend_service_module, "get_available_backends", lambda: available)
    monkeypatch.setattr(backend_service_module, "get_default_backend", lambda: default_backend)
    monkeypatch.setattr(backend_service_module, "iter_backend_specs", lambda: specs)

    def work_pool(name: str | None = None) -> str:
        definition = config.backends.get(name or default_backend)
        if definition is None or definition.work_pool is None:
            return "user-flows-pool"
        return definition.work_pool

    monkeypatch.setattr(backend_service_module, "get_backend_work_pool", work_pool)
    names = labels or {}
    monkeypatch.setattr(
        backend_service_module,
        "get_backend_manifest",
        lambda name: BackendManifest(name=name, label=names.get(name, "")),
    )


def test_lists_configured_and_plugin_backends_without_database_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment(
        monkeypatch,
        configured={
            "lab": BackendDefinition(description="Lab hardware", work_pool="lab-pool"),
            "qubex": BackendDefinition(description="Qubex hardware"),
        },
        plugin_backends=["qubex", "qubex_emulator"],
        default_backend="qubex",
        labels={"qubex": "Qubex", "qubex_emulator": "Qubex emulator"},
    )

    response = _service().list_backends("project-1")

    assert response.default_backend == "qubex"
    assert [backend.model_dump() for backend in response.backends] == [
        {
            "name": "lab",
            "username": "",
            "display_name": "lab",
            "description": "Lab hardware",
            "source": "configured",
            "work_pool": "lab-pool",
            "is_default": False,
        },
        {
            "name": "qubex",
            "username": "",
            "display_name": "Qubex",
            "description": "Qubex hardware",
            "source": "plugin",
            "work_pool": "user-flows-pool",
            "is_default": True,
        },
        {
            "name": "qubex_emulator",
            "username": "",
            "display_name": "Qubex emulator",
            "description": "",
            "source": "plugin",
            "work_pool": "user-flows-pool",
            "is_default": False,
        },
    ]


def test_merges_project_records_and_appends_database_only_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment(
        monkeypatch,
        configured={},
        plugin_backends=["qubex"],
        default_backend="qubex",
    )
    records = {
        "project-1": [
            {"name": "zeta", "username": "carol"},
            {"name": "qubex", "username": ""},
            {"name": "qubex", "username": "alice"},
            {"name": "alpha", "username": "bob"},
            {"name": "qubex", "username": "dave"},
        ],
        "project-2": [{"name": "elsewhere", "username": "erin"}],
    }

    response = _service(records).list_backends("project-1")

    assert [(b.name, b.source, b.username) for b in response.backends] == [
        ("qubex", "plugin", "alice"),
        ("alpha", "database", "bob"),
        ("zeta", "database", "carol"),
    ]
    alpha = response.backends[1]
    assert alpha.display_name == "alpha"
    assert alpha.work_pool == "user-flows-pool"
    assert alpha.is_default is False


def test_a_database_only_default_backend_is_marked_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment(monkeypatch, configured={}, plugin_backends=[], default_backend="lab")

    response = _service({"project-1": [{"name": "lab", "username": "alice"}]}).list_backends(
        "project-1"
    )

    assert [(b.name, b.source, b.is_default) for b in response.backends] == [
        ("lab", "database", True)
    ]


def test_no_backend_is_default_when_none_is_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment(monkeypatch, configured={}, plugin_backends=[], default_backend="")

    response = _service({"project-1": [{"name": "lab", "username": "alice"}]}).list_backends(
        "project-1"
    )

    assert response.default_backend == ""
    assert [b.is_default for b in response.backends] == [False]


def test_an_invalid_plugin_configuration_lists_plugin_and_project_backends(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _deployment(monkeypatch, configured={}, plugin_backends=["qubex"], default_backend="qubex")

    def broken() -> PluginsConfig:
        raise PluginsConfigError("Invalid plugin configuration: backends.lab.work_pool")

    monkeypatch.setattr(backend_service_module, "load_plugins_config", broken)

    response = _service({"project-1": [{"name": "lab", "username": "alice"}]}).list_backends(
        "project-1"
    )

    assert response.default_backend == ""
    assert [(b.name, b.source, b.work_pool) for b in response.backends] == [
        ("qubex", "plugin", "user-flows-pool"),
        ("lab", "database", "user-flows-pool"),
    ]
    assert "plugin configuration is invalid" in caplog.text


def test_an_invalid_configuration_that_also_breaks_plugin_loading_lists_project_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment(monkeypatch, configured={}, plugin_backends=[], default_backend="")

    def broken(*_args: object) -> Any:
        raise PluginsConfigError("Invalid plugin configuration")

    monkeypatch.setattr(backend_service_module, "load_plugins_config", broken)
    monkeypatch.setattr(backend_service_module, "iter_backend_specs", broken)

    response = _service({"project-1": [{"name": "lab", "username": "alice"}]}).list_backends(
        "project-1"
    )

    assert [(b.name, b.source) for b in response.backends] == [("lab", "database")]


def test_a_broken_manifest_falls_back_to_the_backend_name(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _deployment(
        monkeypatch,
        configured={},
        plugin_backends=["broken", "qubex"],
        default_backend="qubex",
        labels={"qubex": "Qubex"},
    )

    def manifest(name: str) -> BackendManifest:
        if name == "broken":
            raise ValueError("incompatible sdk_api_version")
        return BackendManifest(name=name, label="Qubex")

    monkeypatch.setattr(backend_service_module, "get_backend_manifest", manifest)

    response = _service().list_backends("project-1")

    assert [(b.name, b.display_name) for b in response.backends] == [
        ("broken", "broken"),
        ("qubex", "Qubex"),
    ]
    assert "Cannot load the manifest of backend 'broken'" in caplog.text
