"""The ``KnowledgeSpec`` contract: task knowledge a plugin ships as data."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from qdash.plugin_sdk import KnowledgeSpec, PluginSpec


def _plugin(**overrides: Any) -> PluginSpec:
    fields: dict[str, Any] = {
        "id": "lab-knowledge",
        "name": "Lab knowledge",
        "version": "0.1.0",
        "sdk_api_version": "1.2.0",
    }
    fields.update(overrides)
    return PluginSpec(**fields)


def test_defaults_describe_backend_agnostic_base_knowledge() -> None:
    spec = KnowledgeSpec(name="tasks", root="lab_knowledge.data")

    assert (spec.backend, spec.priority) == (None, 0)


@pytest.mark.parametrize(
    "root", ["lab_knowledge", "lab_knowledge.data", "lab_knowledge:ROOT", "lab.paths:root_dir"]
)
def test_root_is_a_package_path_or_a_reference(root: str) -> None:
    assert KnowledgeSpec(name="tasks", root=root, backend="qubex", priority=100).root == root


@pytest.mark.parametrize(
    "root", ["", "lab-knowledge", "lab_knowledge/data", "lab:", ":ROOT", "class.data", 3]
)
def test_a_malformed_root_is_rejected(root: object) -> None:
    with pytest.raises(ValueError, match="dotted package path"):
        KnowledgeSpec(name="tasks", root=root)  # ty: ignore[invalid-argument-type]


def test_a_malformed_name_or_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="knowledge name"):
        KnowledgeSpec(name="Tasks", root="lab_knowledge")
    with pytest.raises(ValueError, match="knowledge backend name"):
        KnowledgeSpec(name="tasks", root="lab_knowledge", backend="Qubex-Emu")


@pytest.mark.parametrize("priority", ["10", 1.5, True])
def test_priority_must_be_an_int(priority: object) -> None:
    with pytest.raises(TypeError, match="priority must be an int"):
        KnowledgeSpec(name="tasks", root="lab_knowledge", priority=priority)  # ty: ignore[invalid-argument-type]


def test_spec_is_frozen_and_hashable() -> None:
    spec = KnowledgeSpec(name="tasks", root="lab_knowledge", backend="qubex")

    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.priority = 5  # ty: ignore[invalid-assignment]
    assert hash(spec) == hash(KnowledgeSpec(name="tasks", root="lab_knowledge", backend="qubex"))


def test_plugin_spec_holds_unique_knowledge_sets() -> None:
    base = KnowledgeSpec(name="base", root="lab_knowledge.base", backend="qubex")
    site = KnowledgeSpec(name="site", root="lab_knowledge.site", priority=100)

    assert _plugin(knowledge=(base, site)).knowledge == (base, site)
    with pytest.raises(ValueError, match="knowledge set 'base' more than once"):
        _plugin(knowledge=(base, dataclasses.replace(site, name="base")))
    with pytest.raises(TypeError, match="knowledge sets must be a tuple of KnowledgeSpec"):
        _plugin(knowledge=[base])
