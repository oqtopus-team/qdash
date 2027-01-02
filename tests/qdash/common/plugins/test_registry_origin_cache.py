"""The registry keeps what discovery found until its cache is cleared, and no longer."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from importlib.metadata import EntryPoint
from typing import TYPE_CHECKING

import pytest

from qdash.common.plugins import clear_plugin_registry_cache
from qdash.common.plugins import registry as plugin_registry
from qdash.common.plugins.registry import (
    discover_disabled_plugins,
    discover_plugins,
    discover_plugins_with_errors,
    get_plugin,
    installed_plugin_ids,
    plugin_source,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .conftest import PluginEnv

SPECS = """
from qdash.plugin_sdk import PluginSpec

LAB = PluginSpec(id="lab", name="lab", version="1.0.0", sdk_api_version="1.0.0")
RENAMED = PluginSpec(id="renamed", name="renamed", version="2.0.0", sdk_api_version="1.0.0")
"""


class Dist:
    """Distribution metadata that counts its reads and, when asked, holds the first one."""

    def __init__(self, name: str, *, hold: bool = False) -> None:
        self._name = name
        self.version = "1.0.0"
        self.reads = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        if not hold:
            self.release.set()

    @property
    def name(self) -> str:
        self.reads += 1
        self.entered.set()
        self.release.wait(timeout=5)
        return self._name


@dataclass
class Published:
    """An installed ``qdash.plugins`` entry point with distribution metadata."""

    name: str
    value: str
    dist: Dist

    def load(self) -> object:
        return EntryPoint(name=self.name, value=self.value, group="qdash.plugins").load()


def install(monkeypatch: pytest.MonkeyPatch, published: Published) -> None:
    monkeypatch.setattr(plugin_registry, "entry_points", lambda **_: (published,))


def publish(monkeypatch: pytest.MonkeyPatch, dist: Dist, name: str = "lab") -> None:
    install(monkeypatch, Published(name, f"{name}_plugin:SPEC", dist))


class HeldDiscovery:
    """``entry_points()`` that holds each call until released, then lists ``published``."""

    def __init__(self, published: Published) -> None:
        self.published = published
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, **_: object) -> tuple[Published, ...]:
        self.entered.set()
        self.release.wait(timeout=5)
        return (self.published,)


def run_during_clear(
    monkeypatch: pytest.MonkeyPatch,
    lookup: Callable[[], object],
    *,
    upgrade: Callable[[], None],
    before: Published | None = None,
) -> list[object]:
    """Run ``lookup`` on a thread held in entry point discovery of ``before``, then
    ``upgrade`` the installed plugins and clear the registry before discovery returns what
    it read. Returns what ``lookup`` returned; an exception it raised fails the test."""
    held = HeldDiscovery(before or Published("lab", "lab_plugin:SPEC", Dist("lab-old")))
    monkeypatch.setattr(plugin_registry, "entry_points", held)
    clear_plugin_registry_cache()
    seen: list[object] = []
    thread = threading.Thread(target=lambda: seen.append(lookup()))
    thread.start()
    assert held.entered.wait(timeout=5)
    upgrade()
    clear_plugin_registry_cache()
    held.release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    return seen


def test_an_origin_is_read_once_per_cache_and_unclaimed_ids_are_not_kept(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = Dist("lab-dist")
    publish(monkeypatch, dist)
    clear_plugin_registry_cache()

    first = plugin_source("lab")
    assert plugin_source("lab") == first and "'lab-dist'" in first
    assert dist.reads == 1
    assert plugin_source("missing") == ""
    assert "missing" not in plugin_registry._discovery.origins

    clear_plugin_registry_cache()
    plugin_source("lab")
    assert dist.reads == 2


def test_a_lookup_in_flight_during_a_clear_never_caches_what_it_read(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = Dist("lab-old", hold=True)
    publish(monkeypatch, old)
    clear_plugin_registry_cache()
    seen: list[str] = []
    lookup = threading.Thread(target=lambda: seen.append(plugin_source("lab")))
    lookup.start()
    assert old.entered.wait(timeout=5)

    # The package is upgraded and the registry cleared while the lookup still reads.
    publish(monkeypatch, Dist("lab-new"))
    clear_plugin_registry_cache()
    old.release.set()
    lookup.join(timeout=5)

    assert seen and "'lab-old'" in seen[0]
    assert "'lab-new'" in plugin_source("lab")


def test_claims_discovered_before_a_clear_are_never_kept_after_it(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    def upgrade() -> None:
        publish(monkeypatch, Dist("lab-new"), name="lab-renamed")

    seen = run_during_clear(monkeypatch, installed_plugin_ids, upgrade=upgrade)

    assert seen == [("lab",)]
    assert installed_plugin_ids() == ("lab-renamed",)


def test_a_source_looked_up_across_a_clear_is_never_kept_under_the_new_generation(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    def upgrade() -> None:
        publish(monkeypatch, Dist("lab-new"))

    seen = run_during_clear(monkeypatch, lambda: plugin_source("lab"), upgrade=upgrade)

    assert len(seen) == 1 and "'lab-old'" in str(seen[0])
    assert plugin_registry._discovery.origins == {}
    assert "'lab-new'" in plugin_source("lab")
    assert "'lab-new'" in plugin_registry._discovery.origins["lab"]


def found_by_get_plugin() -> object:
    spec = get_plugin("lab") or get_plugin("renamed")
    return spec.id if spec is not None else None


def found_with_errors() -> object:
    specs, errors = discover_plugins_with_errors()
    return tuple(spec.id for spec in specs), tuple(error.plugin_id for error in errors)


OPERATIONS: dict[str, tuple[Callable[[], object], object, object]] = {
    "get_plugin": (found_by_get_plugin, "lab", "renamed"),
    "discover_plugins": (
        lambda: tuple(spec.id for spec in discover_plugins()),
        ("lab",),
        ("renamed",),
    ),
    "discover_plugins_with_errors": (found_with_errors, (("lab",), ()), (("renamed",), ())),
    "discover_disabled_plugins": (
        lambda: tuple(claim.plugin_id for claim in discover_disabled_plugins()[1]),
        ("lab",),
        ("renamed",),
    ),
}


@pytest.mark.parametrize("operation", list(OPERATIONS))
def test_an_operation_across_a_rename_and_clear_sees_one_consistent_set_of_plugins(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    module = plugin_env.module("renaming_plugins", SPECS)
    if operation == "discover_disabled_plugins":
        plugin_env.plugins_yaml("plugins: {lab: {enabled: false}, renamed: {enabled: false}}\n")
    lookup, during, after = OPERATIONS[operation]

    def upgrade() -> None:
        install(monkeypatch, Published("renamed", f"{module}:RENAMED", Dist("renamed-dist")))

    before = Published("lab", f"{module}:LAB", Dist("lab-dist"))
    seen = run_during_clear(monkeypatch, lookup, upgrade=upgrade, before=before)

    # The operation finishes on the entry points it started with, without a KeyError or a
    # spurious load error, and keeps none of them; the next one sees the rename.
    assert seen == [during]
    assert "lab" not in plugin_registry._discovery.specs
    assert "lab" not in plugin_registry._discovery.origins
    assert lookup() == after
