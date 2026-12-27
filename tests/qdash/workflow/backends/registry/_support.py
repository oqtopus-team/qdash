"""Backends, adapter factories, and helpers shared by the backend registry tests."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from typing_extensions import override

from qdash.plugin_sdk import BaseBackend, ExecutionConfigProtocol
from qdash.workflow.engine.config import ExecutionConfig

ADAPTERS = "qdash_test_backend_adapters"
REPO_PLUGINS_YAML = Path(__file__).resolve().parents[5] / "config" / "app" / "plugins.yaml"


class CustomBackend(BaseBackend):
    name = "custom"

    def __init__(self, config: Mapping[str, Any]) -> None:
        self.config = config
        self.prepared: list[str] = []

    @override
    def connect(self) -> None:
        pass

    @override
    def disconnect(self) -> None:
        pass

    @property
    @override
    def is_connected(self) -> bool:
        return False

    @override
    def version(self) -> str:
        return "custom-1"

    @override
    def get_instance(self) -> object:
        return object()

    @override
    def prepare_for_execution(self, config: ExecutionConfigProtocol, task_manager_id: str) -> None:
        self.prepared.append(task_manager_id)


class AbstractCustomBackend(BaseBackend):
    """Leaves every abstract method unimplemented."""


class NotABackend:
    def __init__(self, config: Mapping[str, Any]) -> None:
        self.config = config


class MuxAwareBackend(CustomBackend):
    def __init__(self, config: Mapping[str, Any], *, mux_mapping: object = None) -> None:
        super().__init__(config)
        self.mux_mapping = mux_mapping


class ImportFailingBackend(CustomBackend):
    def __init__(self, config: Mapping[str, Any]) -> None:
        super().__init__(config)
        raise ImportError("hardware_sdk")


def make_custom(config: Mapping[str, Any]) -> BaseBackend:
    return CustomBackend({**config, "from_factory": True})


def make_mux_aware(config: Mapping[str, Any], mux_mapping: object = None) -> BaseBackend:
    return MuxAwareBackend(config, mux_mapping=mux_mapping)


def make_with_options(config: Mapping[str, Any], **options: object) -> BaseBackend:
    return CustomBackend({**config, **options})


def make_wrong(config: Mapping[str, Any]) -> object:
    return NotABackend(config)


InstallPlugins = Callable[..., None]
FROM_MY_LAB = "plugin 'my-lab'"


WriteBackendYaml = Callable[[Mapping[str, Mapping[str, Any]]], None]


def _config(backend_name: str) -> ExecutionConfig:
    return ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0", "1"],
        execution_id="exec-1",
        project_id="project-1",
        backend_name=backend_name,
    )
