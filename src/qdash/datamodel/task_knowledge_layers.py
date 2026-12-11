"""Task knowledge sources and the layered registry built from them.

Task knowledge comes from layers, lowest first:

1. Each enabled plugin's ``KnowledgeSpec``, ordered by ``(priority, scoped, plugin id,
   spec name)``: a higher ``priority`` wins, and at equal priority a backend-scoped set wins
   over a backend-agnostic one.
2. The local ``config/task-knowledge/task-knowledge.json`` (or the legacy
   ``config/task-knowledge.json``), the deployment's own override, which always wins.

A lookup for a backend sees only the agnostic layers and that backend's layers, so two backends
may each describe a task of one name. One broken plugin layer is logged once and skipped; the
other layers keep working.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from qdash.datamodel.task_knowledge import TaskKnowledge
    from qdash.plugin_sdk import KnowledgeSpec, PluginSpec

logger = logging.getLogger(__name__)

KNOWLEDGE_JSON: Final = "task-knowledge.json"

_LOCAL_TIER: Final = 1
_PLUGIN_TIER: Final = 0

Rank = tuple[int, int, int, str, str]
"""``(tier, priority, scoped, plugin id, spec name)``; a higher rank wins."""


@dataclass(frozen=True)
class KnowledgeSource:
    """Where one layer's knowledge lives on disk."""

    label: str
    path: Path
    rank: Rank
    backend: str | None = None
    raise_errors: bool = False
    """The local override reports a broken file to the caller; a plugin layer is skipped."""

    def signature(self) -> tuple[object, ...]:
        """The identity of the files on disk, so a change rebuilds the layer.

        Raises:
            OSError: The path cannot be read.
        """
        if self.path.is_file():
            stat = self.path.stat()
            return (str(self.path), stat.st_mtime_ns, stat.st_size)
        json_path = self.path / KNOWLEDGE_JSON
        if json_path.is_file():
            stat = json_path.stat()
            return (str(json_path), stat.st_mtime_ns, stat.st_size)
        # Every visible file counts: an example whose figure appears or disappears is
        # kept or dropped by the parser, so images change the entries too.
        stats = tuple(
            (str(file), file.stat().st_mtime_ns, file.stat().st_size)
            for file in sorted(self.path.rglob("*"))
            if file.is_file() and not _hidden(file.relative_to(self.path))
        )
        return (str(self.path), stats)


def _hidden(relative: Path) -> bool:
    return any(part.startswith(".") or part == "__pycache__" for part in relative.parts)


@dataclass(frozen=True)
class KnowledgeLayer:
    """The entries one source supplies."""

    source: KnowledgeSource
    entries: Mapping[str, TaskKnowledge]


@dataclass(frozen=True)
class LayeredRegistry:
    """Task knowledge by task name across layers, sorted lowest rank first."""

    layers: tuple[KnowledgeLayer, ...] = ()

    @property
    def scoped_backends(self) -> frozenset[str]:
        """The backends some layer is scoped to."""
        return frozenset(
            layer.source.backend for layer in self.layers if layer.source.backend is not None
        )

    def _visible(self, backend: str | None) -> Iterable[KnowledgeLayer]:
        """The layers a lookup for ``backend`` sees, highest rank first."""
        return (
            layer
            for layer in reversed(self.layers)
            if layer.source.backend is None or layer.source.backend == backend
        )

    def get(
        self, task_name: str, *, backend: str | None, any_backend: bool
    ) -> TaskKnowledge | None:
        """The highest-ranked entry for ``task_name`` that ``backend`` sees.

        With ``any_backend``, a task no visible layer describes falls back to the
        highest-ranked layer of any backend.
        """
        for layer in self._visible(backend):
            entry = layer.entries.get(task_name)
            if entry is not None:
                return entry
        if not any_backend:
            return None
        for layer in reversed(self.layers):
            entry = layer.entries.get(task_name)
            if entry is not None:
                return entry
        return None

    def names(self, *, backend: str | None, any_backend: bool) -> list[str]:
        """Task names in first-seen order, lowest layer first."""
        layers = self.layers if any_backend else tuple(reversed(tuple(self._visible(backend))))
        seen: dict[str, None] = {}
        for layer in layers:
            seen.update(dict.fromkeys(layer.entries))
        return list(seen)


_reported: set[tuple[str, str]] = set()
_roots: dict[tuple[str, KnowledgeSpec], Path | None] = {}
_lock = threading.Lock()


def warn_once(label: str, problem: str, *, skipped: bool = True) -> None:
    """Log ``problem`` of the source ``label`` at WARNING the first time it is seen.

    ``skipped`` says the whole source was left out; otherwise only part of it is affected.
    """
    key = (label, problem)
    with _lock:
        if key in _reported:
            return
        _reported.add(key)
    if skipped:
        logger.warning("Skipping task knowledge from %s: %s", label, problem)
    else:
        logger.warning("Task knowledge from %s: %s", label, problem)


def clear_layer_caches() -> None:
    """Forget resolved plugin roots and reported problems."""
    with _lock:
        _reported.clear()
        _roots.clear()


def _package_dir(package: str) -> Path:
    """The directory of ``package``, imported only as far as ``find_spec`` needs.

    Raises:
        ModuleNotFoundError: ``package`` cannot be found.
        ValueError: ``package`` is a plain module, not a package.
    """
    spec = importlib.util.find_spec(package)
    if spec is None:
        msg = f"package {package!r} cannot be found"
        raise ModuleNotFoundError(msg)
    locations = list(spec.submodule_search_locations or ())
    if not locations:
        msg = f"{package!r} is a module, not a package directory"
        raise ValueError(msg)
    return Path(locations[0])


def _resolve_root(knowledge: KnowledgeSpec) -> Path | None:
    """The path ``knowledge.root`` names; ``None`` when its resolver returns nothing.

    Raises:
        Exception: The import or the resolver failed, or it returned something else.
    """
    if ":" not in knowledge.root:
        return _package_dir(knowledge.root)
    from qdash.common.plugins.targets import import_target

    target = import_target(knowledge.root)
    if callable(target) and not isinstance(target, (str, os.PathLike)):
        target = target()
    if target is None:
        return None
    if isinstance(target, (str, os.PathLike)):
        return Path(target)
    msg = f"{knowledge.root!r} gave {type(target).__name__}, not a path"
    raise TypeError(msg)


def _plugin_root(plugin: PluginSpec, knowledge: KnowledgeSpec, label: str) -> Path | None:
    key = (plugin.id, knowledge)
    with _lock:
        if key in _roots:
            return _roots[key]
    try:
        root = _resolve_root(knowledge)
    except Exception as error:
        from qdash.common.plugins.errors import describe_error

        warn_once(label, describe_error(error))
        root = None
    with _lock:
        _roots[key] = root
    return root


def plugin_sources() -> list[KnowledgeSource]:
    """The enabled plugins' knowledge sources, lowest rank first; never raises ``Exception``."""
    try:
        from qdash.common.plugins.registry import iter_knowledge_specs

        specs = iter_knowledge_specs()
    except Exception as error:
        from qdash.common.plugins.errors import describe_error

        warn_once("qdash.plugins", describe_error(error))
        return []
    sources: list[KnowledgeSource] = []
    for plugin, knowledge in specs:
        label = f"plugin {plugin.id!r} knowledge {knowledge.name!r}"
        root = _plugin_root(plugin, knowledge, label)
        if root is None:
            continue
        if not root.exists():
            warn_once(label, f"{root} does not exist")
            continue
        rank: Rank = (
            _PLUGIN_TIER,
            knowledge.priority,
            int(knowledge.backend is not None),
            plugin.id,
            knowledge.name,
        )
        sources.append(KnowledgeSource(label, root, rank, backend=knowledge.backend))
    sources.sort(key=lambda source: source.rank)
    return sources


def local_source(json_path: Path) -> KnowledgeSource:
    """The deployment's ``task-knowledge.json``, ranked above every plugin."""
    return KnowledgeSource(
        "local config", json_path, (_LOCAL_TIER, 0, 0, "", ""), raise_errors=True
    )


def _attach(entry: TaskKnowledge, source: KnowledgeSource) -> TaskKnowledge:
    entry._backend = source.backend
    entry._source = source.label
    return entry


def _load_markdown_tree(source: KnowledgeSource) -> dict[str, TaskKnowledge]:
    from qdash.datamodel.task_knowledge import TaskKnowledge
    from qdash.datamodel.task_knowledge_markdown import read_markdown_tree

    found, warnings = read_markdown_tree(source.path)
    for warning in warnings:
        warn_once(source.label, warning, skipped=False)
    entries: dict[str, TaskKnowledge] = {}
    for task_dir, data in found:
        try:
            entry = TaskKnowledge(**data)
        except ValidationError as error:
            problem = f"{task_dir.name}: {error.error_count()} invalid field(s); task skipped"
            warn_once(source.label, problem, skipped=False)
            continue
        if entry.name in entries:
            problem = f"task {entry.name!r} is described twice; the last wins"
            warn_once(source.label, problem, skipped=False)
        entry._task_dir = task_dir
        # Figures of the entry must also stay inside the plugin's knowledge root.
        entry._knowledge_root = source.path
        entries[entry.name] = _attach(entry, source)
    return entries


def load_layer(source: KnowledgeSource) -> KnowledgeLayer:
    """Read the entries of ``source``.

    Raises:
        ValueError: The JSON document is malformed.
        OSError: A file cannot be read.
    """
    from qdash.datamodel.task_knowledge import build_registry_from_json

    if source.path.is_file():
        json_path: Path | None = source.path
    elif (source.path / KNOWLEDGE_JSON).is_file():
        json_path = source.path / KNOWLEDGE_JSON
    else:
        json_path = None
    if json_path is None:
        return KnowledgeLayer(source, _load_markdown_tree(source))
    entries = build_registry_from_json(json_path)
    for entry in entries.values():
        if not source.raise_errors:
            # The local checkout's figures resolve through the repository directory, as before.
            entry._knowledge_root = json_path.parent
        _attach(entry, source)
    return KnowledgeLayer(source, entries)
