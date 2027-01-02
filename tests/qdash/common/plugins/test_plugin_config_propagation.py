"""Target planner and backend targets of a plugin receive its validated ``plugins.yaml``
config."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import PluginConfigError, register_plugin
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendSpec, PluginSpec, TargetPlannerSpec
from qdash.workflow.backends.registry import build_backend
from qdash.workflow.planning.registry import (
    TargetPlannerRegistrationError,
    get_target_planner,
)

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv

MODULE = """
from pydantic import BaseModel

from qdash.plugin_sdk import BaseBackend, TargetPlan


class LabConfig(BaseModel):
    rounds: int = 1


class ConfiguredScheduler:
    name = "lab-1q"
    supported_kinds = frozenset({"one_qubit"})

    def __init__(self, config):
        self.config = config

    def plan(self, request):
        return TargetPlan(())


class PlainScheduler:
    name = "plain-1q"
    supported_kinds = frozenset({"one_qubit"})

    def plan(self, request):
        return TargetPlan(())


def make_scheduler(config):
    scheduler = ConfiguredScheduler(config)
    scheduler.name = "factory-1q"
    return scheduler


class _Backend(BaseBackend):
    name = "lab"

    def __init__(self, config, **keywords):
        self.config = config
        self.keywords = keywords

    def connect(self):
        pass

    def disconnect(self):
        pass

    def is_connected(self):
        return True

    def version(self):
        return "1"

    def get_instance(self):
        return None


class ConfiguredBackend(_Backend):
    def __init__(self, config, *, mux_mapping=None, plugin_config=None):
        super().__init__(config, mux_mapping=mux_mapping, plugin_config=plugin_config)


class PlainBackend(_Backend):
    def __init__(self, config, *, mux_mapping=None):
        super().__init__(config, mux_mapping=mux_mapping)


def make_backend(config, plugin_config):
    return ConfiguredBackend(config, plugin_config=plugin_config)
"""


def _register(module: str, *, config_schema: str | None, **specs: object) -> None:
    register_plugin(
        PluginSpec(
            id="lab",
            name="Lab",
            version="1.0.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            config_schema=config_schema,
            **specs,  # ty: ignore[invalid-argument-type]
        )
    )


@pytest.fixture
def module(plugin_env: PluginEnv) -> str:
    name = plugin_env.module("lab", MODULE)
    plugin_env.plugins_yaml("backends: {}\nplugins: {lab: {config: {rounds: 3}}}\n")
    return name


def test_a_planner_class_receives_the_validated_config(module: str) -> None:
    _register(
        module,
        config_schema=f"{module}:LabConfig",
        target_planners=(TargetPlannerSpec("lab-1q", f"{module}:ConfiguredScheduler"),),
    )

    scheduler: Any = get_target_planner("lab-1q")

    assert type(scheduler.config).__name__ == "LabConfig"
    assert scheduler.config.rounds == 3


def test_a_planner_factory_receives_the_raw_config_without_a_schema(module: str) -> None:
    _register(
        module,
        config_schema=None,
        target_planners=(TargetPlannerSpec("factory-1q", f"{module}:make_scheduler"),),
    )

    scheduler: Any = get_target_planner("factory-1q")

    assert scheduler.config == {"rounds": 3}


def test_a_planner_without_a_config_parameter_is_built_without_arguments(module: str) -> None:
    _register(
        module,
        config_schema=f"{module}:LabConfig",
        target_planners=(TargetPlannerSpec("plain-1q", f"{module}:PlainScheduler"),),
    )

    assert get_target_planner("plain-1q").name == "plain-1q"


def test_a_rejected_planner_config_fails_without_quoting_it(
    plugin_env: PluginEnv, module: str
) -> None:
    plugin_env.plugins_yaml("backends: {}\nplugins: {lab: {config: {rounds: secret-xyz}}}\n")
    _register(
        module,
        config_schema=f"{module}:LabConfig",
        target_planners=(TargetPlannerSpec("lab-1q", f"{module}:ConfiguredScheduler"),),
    )

    with pytest.raises(TargetPlannerRegistrationError) as caught:
        get_target_planner("lab-1q")

    error: BaseException | None = caught.value
    while error is not None:
        assert "secret-xyz" not in str(error)
        assert isinstance(error, (TargetPlannerRegistrationError, PluginConfigError))
        error = error.__cause__


def test_a_backend_class_receives_the_plugin_config_and_keeps_mux_mapping(module: str) -> None:
    _register(
        module,
        config_schema=f"{module}:LabConfig",
        backends=(BackendSpec("lab", f"{module}:ConfiguredBackend"),),
    )
    mapping = object()

    backend: Any = build_backend("lab", {"chip_id": "chip-1"}, mux_mapping=mapping)  # ty: ignore[invalid-argument-type]

    assert backend.config == {"chip_id": "chip-1"}
    keywords = backend.keywords
    assert keywords["mux_mapping"] is mapping
    assert keywords["plugin_config"].rounds == 3


def test_a_backend_factory_receives_the_plugin_config(module: str) -> None:
    _register(
        module,
        config_schema=None,
        backends=(BackendSpec("lab", f"{module}:make_backend"),),
    )

    backend: Any = build_backend("lab", {"chip_id": "chip-1"})

    assert backend.keywords["plugin_config"] == {"rounds": 3}


def test_a_backend_without_plugin_config_is_built_as_before(module: str) -> None:
    _register(
        module,
        config_schema=f"{module}:LabConfig",
        backends=(BackendSpec("lab", f"{module}:PlainBackend"),),
    )

    backend: Any = build_backend("lab", {"chip_id": "chip-1"})

    assert backend.config == {"chip_id": "chip-1"}
    assert backend.keywords == {"mux_mapping": None}
