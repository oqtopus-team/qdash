"""A backend offers optional capabilities at run time; backends without any are unaffected."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BackendManifest,
    BaseBackend,
    ConfigTreeSpec,
    MuxLayoutSpec,
    ParameterYamlSyncSpec,
)


@dataclass(frozen=True)
class FluxTuning(BackendCapability):
    """A capability a lab declares without any change to the SDK."""

    max_bias_v: float = 1.0


@dataclass(frozen=True)
class FastReset(BackendCapability):
    """Another lab capability, offered only by some sessions."""


class PlainBackend(BaseBackend):
    """A backend written before runtime capabilities existed."""

    name = "plain_lab"

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    @override
    def connect(self) -> None:
        pass

    @override
    def get_instance(self) -> object:
        return object()


class FluxBackend(PlainBackend):
    name = "flux_lab"
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (FluxTuning(max_bias_v=0.5),)


class SessionBackend(PlainBackend):
    """Offers ``FastReset`` only when the session config asks for it."""

    name = "session_lab"

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (FastReset(),) if self.config.get("fast_reset") else ()


def test_backend_without_capabilities_reports_none() -> None:
    backend = PlainBackend({})

    assert backend.get_capabilities() == ()
    assert backend.get_capability(FluxTuning) is None
    assert not backend.has_capability(FluxTuning)
    assert BaseBackend.capabilities == ()


def test_class_level_capability_resolves_by_type() -> None:
    backend = FluxBackend({})

    assert backend.get_capability(FluxTuning) == FluxTuning(max_bias_v=0.5)
    assert backend.has_capability(FluxTuning)
    assert backend.has_capability(BackendCapability)
    assert backend.get_capability(FastReset) is None


def test_instance_capabilities_follow_the_session() -> None:
    assert SessionBackend({"fast_reset": True}).has_capability(FastReset)
    assert not SessionBackend({}).has_capability(FastReset)


def test_first_matching_capability_wins() -> None:
    class TwoFlux(PlainBackend):
        capabilities: ClassVar[tuple[BackendCapability, ...]] = (
            FluxTuning(max_bias_v=0.1),
            FluxTuning(max_bias_v=0.2),
        )

    assert TwoFlux({}).get_capability(FluxTuning) == FluxTuning(max_bias_v=0.1)


def test_manifest_names_its_capabilities_in_order() -> None:
    manifest = BackendManifest(
        name="named_lab",
        capabilities=(
            ConfigTreeSpec(root_resolver=lambda: None),
            ParameterYamlSyncSpec(),
            MuxLayoutSpec(requirement="any"),
        ),
    )

    assert manifest.capability_names() == (
        "ConfigTreeSpec",
        "ParameterYamlSyncSpec",
        "MuxLayoutSpec",
    )
    assert BackendManifest(name="bare_lab").capability_names() == ()
