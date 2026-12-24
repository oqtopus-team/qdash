"""Without the qubex library, the Qubex backend names the extra that installs it."""

from __future__ import annotations

import sys

import pytest

from qdash.workflow.backends.factory import create_backend
from qdash_qubex.backend import QubexBackend
from qdash_qubex.backend.adapter import MISSING_QUBEX_MESSAGE


@pytest.fixture
def qubex_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry makes ``import qubex`` raise ImportError.
    monkeypatch.setitem(sys.modules, "qubex", None)


@pytest.mark.usefixtures("qubex_missing")
def test_construction_raises_install_guidance() -> None:
    with pytest.raises(ImportError, match=r"Did you install qubex\?") as exc_info:
        QubexBackend({})

    assert str(exc_info.value) == MISSING_QUBEX_MESSAGE
    assert "backend extra" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, ImportError)


@pytest.mark.usefixtures("qubex_missing")
def test_registry_passes_the_guidance_through() -> None:
    with pytest.raises(ImportError) as exc_info:
        create_backend("qubex", {})

    assert str(exc_info.value) == MISSING_QUBEX_MESSAGE
    assert isinstance(exc_info.value.__cause__, ImportError)
