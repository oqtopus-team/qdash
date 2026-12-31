"""Install the frozen plugin fixtures as ``qdash.plugins`` entry points, isolated per test.

The fixtures are plain packages under ``tests/compatibility/plugins/``. The ``frozen_env``
fixture publishes the chosen ones through real ``EntryPoint`` objects, points QDash at an
empty configuration tree, and undoes every registration, task import, and cache afterwards.
"""

from __future__ import annotations

import sys
import textwrap
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, EntryPoints
from typing import TYPE_CHECKING

import pytest
import yaml

from qdash.api.lib.backend_manifest import clear_backend_manifest_cache
from qdash.api.lib.task_catalog import clear_declared_catalog_cache
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.metrics import clear_metrics_config_cache
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.config.topology import clear_topology_cache
from qdash.common.plugins import clear_event_bus, clear_plugin_registry_cache
from qdash.common.plugins import registry as plugin_registry
from qdash.datamodel.task_knowledge import clear_task_knowledge_cache
from qdash.plugin_sdk.testing import isolated_task_registry
from qdash.workflow.backends import registry as backend_registry
from qdash.workflow.calibtasks import extensions, loader
from qdash.workflow.engine.scheduler import registry as scheduler_registry

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

FIXTURES = "tests.compatibility.plugins.sdk_v1_0"

HEALTHY: dict[str, str] = {
    "frozen-minimal-lab": f"{FIXTURES}.minimal_backend.plugin:PLUGIN",
    "frozen-task-pack": f"{FIXTURES}.task_pack.plugin:PLUGIN",
    "frozen-observer": f"{FIXTURES}.observer.plugin:PLUGIN",
    "frozen-data": f"{FIXTURES}.data_plugin.plugin:PLUGIN",
}
"""Entry points of the plugins a QDash on SDK API 1.x must load, keyed by plugin id."""

INCOMPATIBLE: dict[str, str] = {
    "frozen-future-major": f"{FIXTURES}.incompatible_future.plugin:NEXT_MAJOR",
    "frozen-future-minor": f"{FIXTURES}.incompatible_future.plugin:NEXT_MINOR",
}
MALFORMED: dict[str, str] = {
    "frozen-mismatched": f"{FIXTURES}.malformed_plugin.plugin:MISMATCHED_ID",
    "frozen-not-a-spec": f"{FIXTURES}.malformed_plugin.plugin:NOT_A_SPEC",
    "frozen-malformed-version": f"{FIXTURES}.malformed_plugin.plugin:malformed_version",
}
HEAVY_MODULE = f"{FIXTURES}.incompatible_future.heavy"

# The core metrics the merged configuration starts from; a plugin metric never replaces one.
CORE_METRICS = {
    "qubit_metrics": {
        "t1": {"title": "Core T1", "unit": "μs", "scale": 1, "evaluation": {"mode": "maximize"}}
    },
    "coupling_metrics": {},
    "color_scale": {"colors": ["#000000", "#ffffff"]},
}


@dataclass
class FrozenEnv:
    """The entry points and configuration tree a test runs QDash against."""

    monkeypatch: pytest.MonkeyPatch
    config_dir: Path
    calib_dir: Path
    installed: dict[str, str] = field(default_factory=dict)

    def install(self, *groups: dict[str, str]) -> None:
        """Publish exactly the entry points of ``groups`` and drop every cached lookup."""
        self.installed = {name: value for group in groups for name, value in group.items()}
        published = EntryPoints(
            EntryPoint(name=name, value=value, group="qdash.plugins")
            for name, value in self.installed.items()
        )

        def select(*, group: str, name: str | None = None) -> EntryPoints:
            found = published.select(group=group)
            return found if name is None else found.select(name=name)

        self.monkeypatch.setattr(plugin_registry, "entry_points", select)
        _clear_caches()

    def plugins_yaml(self, text: str) -> None:
        """Replace ``plugins.yaml`` and drop the cached configuration."""
        (self.config_dir / "app/plugins.yaml").write_text(textwrap.dedent(text), encoding="utf-8")
        _clear_caches()


def _clear_caches() -> None:
    clear_plugin_registry_cache()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    clear_backend_manifest_cache()
    clear_declared_catalog_cache()
    clear_topology_cache()
    clear_metrics_config_cache()
    clear_task_knowledge_cache()
    clear_event_bus()


@pytest.fixture
def frozen_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[FrozenEnv]:
    """QDash with no plugins installed yet, an empty config tree, and no loaded tasks."""
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    (config_dir / "domain").mkdir()
    (config_dir / "app/plugins.yaml").write_text("backends: {}\n", encoding="utf-8")
    (config_dir / "domain/metrics.yaml").write_text(
        yaml.safe_dump(CORE_METRICS, allow_unicode=True), encoding="utf-8"
    )
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH", "CALIB_TASKS_EXTRA_PATHS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(backend_registry, "_registered", {})
    monkeypatch.setattr(scheduler_registry, "_registered_planners", {})
    monkeypatch.setattr(loader, "_published", {})
    monkeypatch.setattr(loader, "_definitions", {})
    monkeypatch.setattr(extensions, "_failed_modules", set())
    env = FrozenEnv(monkeypatch=monkeypatch, config_dir=config_dir, calib_dir=tmp_path / "calib")
    with isolated_task_registry("tests.compatibility.plugins"):
        env.install()
        try:
            yield env
        finally:
            _clear_caches()
    for name in [name for name in sys.modules if name.startswith(f"{FIXTURES}.")]:
        del sys.modules[name]
    _clear_caches()
