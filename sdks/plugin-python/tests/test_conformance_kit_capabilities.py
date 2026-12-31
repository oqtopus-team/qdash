"""The conformance kit checks a manifest's metrics file and a backend's runtime capabilities."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import BackendCapability, BackendManifest, BaseBackend
from qdash.plugin_sdk.testing import assert_backend_conforms, assert_manifest_conforms

if TYPE_CHECKING:
    from pathlib import Path

METRICS = "qubit_metrics:\n  readout_power:\n    title: Readout power\n    unit: dBm\n"


@dataclass(frozen=True)
class FluxTuning(BackendCapability):
    """A capability a lab defines for itself."""


class LabBackend(BaseBackend):
    name = "lab"

    def __init__(self) -> None:
        self.instance: object | None = None

    @override
    def connect(self) -> None:
        self.instance = object()

    @override
    def disconnect(self) -> None:
        self.instance = None

    @property
    def is_connected(self) -> bool:
        return self.instance is not None

    @override
    def version(self) -> str:
        return "lab 1"

    def get_instance(self) -> object:
        return self.instance


class CapableBackend(LabBackend):
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (FluxTuning(),)


@dataclass(frozen=True)
class Thermometry(BackendCapability):
    """A capability that needs the backend instance."""

    backend: object


class ExtendingBackend(CapableBackend):
    """Adds an instance-bound capability to the ones its class declares."""

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (*self.capabilities, Thermometry(self))


class DroppingBackend(CapableBackend):
    """Rebuilds its capabilities by hand and leaves out the one its class declares."""

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (Thermometry(self),)


class ListCapabilitiesBackend(LabBackend):
    @override
    def get_capabilities(self) -> Any:
        return [FluxTuning()]


class ForeignCapabilityBackend(LabBackend):
    @override
    def get_capabilities(self) -> Any:
        return ("flux",)


class TruthyHasCapabilityBackend(CapableBackend):
    @override
    def has_capability(self, capability_type: type[BackendCapability]) -> Any:
        return 1


class DenyingBackend(CapableBackend):
    @override
    def has_capability(self, capability_type: type[BackendCapability]) -> bool:
        return False


def _manifest(resolver: Any) -> BackendManifest:
    return BackendManifest(name="lab", metrics_path_resolver=resolver)


def test_a_readable_metrics_file_or_none_conforms(tmp_path: Path) -> None:
    metrics = tmp_path / "metrics.yaml"
    metrics.write_text(METRICS, encoding="utf-8")

    assert_manifest_conforms(_manifest(lambda: metrics))
    assert_manifest_conforms(_manifest(lambda: None))
    assert_manifest_conforms(BackendManifest(name="lab"))


def test_a_metrics_file_that_cannot_be_used_is_rejected(tmp_path: Path) -> None:
    empty = tmp_path / "empty.yaml"
    empty.write_text("  \n", encoding="utf-8")

    with pytest.raises(AssertionError, match="is empty"):
        assert_manifest_conforms(_manifest(lambda: empty))
    with pytest.raises(AssertionError, match="not an existing file"):
        assert_manifest_conforms(_manifest(lambda: tmp_path / "missing.yaml"))
    with pytest.raises(AssertionError, match="not an existing file"):
        assert_manifest_conforms(_manifest(lambda: tmp_path))
    with pytest.raises(AssertionError, match="not a Path or None"):
        assert_manifest_conforms(_manifest(lambda: str(empty)))


def test_a_failing_metrics_resolver_is_rejected() -> None:
    def explode() -> Path:
        msg = "no metrics"
        raise RuntimeError(msg)

    with pytest.raises(AssertionError, match="metrics_path_resolver raised"):
        assert_manifest_conforms(_manifest(explode))


@pytest.mark.parametrize("backend", [LabBackend(), CapableBackend(), ExtendingBackend()])
def test_a_backend_with_or_without_capabilities_conforms(backend: LabBackend) -> None:
    assert_backend_conforms(backend)

    assert not backend.is_connected


@pytest.mark.parametrize(
    ("backend", "message"),
    [
        (ListCapabilitiesBackend(), "must return a tuple of BackendCapability"),
        (ForeignCapabilityBackend(), "must return a tuple of BackendCapability"),
        (TruthyHasCapabilityBackend(), r"has_capability\(BackendCapability\) must return a bool"),
        (DenyingBackend(), "lists FluxTuning, but has_capability"),
        (
            DroppingBackend(),
            "declares FluxTuning in its class capabilities, but get_capabilities.. leaves it out",
        ),
    ],
)
def test_a_backend_breaking_the_capability_contract_is_rejected(
    backend: BaseBackend, message: str
) -> None:
    with pytest.raises(AssertionError, match=message):
        assert_backend_conforms(backend)
