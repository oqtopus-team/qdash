"""An isolated plugin environment: a temporary package, ``plugins.yaml``, and entry points."""

from __future__ import annotations

import importlib
import sys
import textwrap
from dataclasses import dataclass
from importlib.metadata import EntryPoint, EntryPoints
from typing import TYPE_CHECKING

import pytest

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.plugins import clear_event_bus, clear_plugin_registry_cache
from qdash.common.plugins import registry as plugin_registry

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PACKAGE = "qdash_test_platform_plugins"


@dataclass
class PluginEnv:
    """Write plugin modules and deployment settings for one test."""

    package_dir: Path
    config_dir: Path
    monkeypatch: pytest.MonkeyPatch

    def module(self, name: str, source: str) -> str:
        """Write ``<PACKAGE>.<name>`` and return its dotted path."""
        (self.package_dir / f"{name}.py").write_text(textwrap.dedent(source), encoding="utf-8")
        importlib.invalidate_caches()
        return f"{PACKAGE}.{name}"

    def plugins_yaml(self, text: str) -> None:
        """Replace ``config/app/plugins.yaml`` and drop the cached configuration."""
        (self.config_dir / "app/plugins.yaml").write_text(textwrap.dedent(text), encoding="utf-8")
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()

    def entry_points(self, **targets: str) -> None:
        """Install ``qdash.plugins`` entry points named by plugin id."""
        installed = EntryPoints(
            EntryPoint(name=name, value=value, group="qdash.plugins")
            for name, value in targets.items()
        )

        def select(*, group: str, name: str | None = None) -> EntryPoints:
            found = installed.select(group=group)
            return found if name is None else found.select(name=name)

        self.monkeypatch.setattr(plugin_registry, "entry_points", select)
        clear_plugin_registry_cache()


@pytest.fixture
def plugin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PluginEnv]:
    root = tmp_path / "site-packages"
    package_dir = root / PACKAGE
    package_dir.mkdir(parents=True)
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    env = PluginEnv(package_dir=package_dir, config_dir=config_dir, monkeypatch=monkeypatch)
    env.plugins_yaml("backends: {}\n")
    env.entry_points()
    clear_event_bus()
    yield env
    clear_event_bus()
    clear_plugin_registry_cache()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    for name in [name for name in sys.modules if name.split(".")[0] == PACKAGE]:
        del sys.modules[name]
