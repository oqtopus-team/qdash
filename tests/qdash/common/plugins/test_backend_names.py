"""The API, the worker, and plugin diagnostics share one backend name rule."""

from __future__ import annotations

import pytest

from qdash.api.lib.backend_manifest import register_backend_manifest
from qdash.common.plugins import (
    BACKEND_NAME_PATTERN,
    is_valid_backend_name,
    validate_backend_name,
)
from qdash.plugin_sdk import BackendManifest
from qdash.workflow.backends.registry import BackendRegistrationError
from qdash.workflow.backends.registry import validate_backend_name as worker_validate

VALID_NAMES = ["qubex", "qubex_emulator", "a", "lab2", "my_backend_", "a_1_b"]
# Trailing and leading newlines guard against ``$`` matching before a final newline.
INVALID_NAMES: list[object] = [
    "",
    "Qubex",
    "1lab",
    "_lab",
    "my-lab",
    "my lab",
    "my.lab",
    "lab\n",
    "\nlab",
    "\uff51ubex",
    None,
    1,
    b"qubex",
    ["qubex"],
]


@pytest.mark.parametrize("name", VALID_NAMES)
def test_valid_names_are_accepted(name: str) -> None:
    assert is_valid_backend_name(name)
    assert validate_backend_name(name) == name
    assert worker_validate(name) == name


@pytest.mark.parametrize("name", INVALID_NAMES)
def test_invalid_names_are_rejected_with_the_shared_message(name: object) -> None:
    expected = (
        f"Invalid backend name {name!r}: a backend name must be a lowercase "
        "identifier such as 'my_backend'"
    )
    assert not is_valid_backend_name(name)
    with pytest.raises(ValueError, match=r"^Invalid backend name") as excinfo:
        validate_backend_name(name)
    assert str(excinfo.value) == expected
    assert type(excinfo.value) is ValueError


@pytest.mark.parametrize("name", INVALID_NAMES)
def test_worker_registry_keeps_its_own_error_type(name: object) -> None:
    with pytest.raises(BackendRegistrationError) as excinfo:
        worker_validate(name)  # ty: ignore[invalid-argument-type]
    assert str(excinfo.value).startswith(f"Invalid backend name {name!r}:")


def test_pattern_is_anchored() -> None:
    assert BACKEND_NAME_PATTERN.pattern == r"^[a-z][a-z0-9_]*$"


def test_manifest_registration_rejects_an_invalid_name() -> None:
    manifest = BackendManifest(name="Bad-Name")
    with pytest.raises(ValueError, match="Invalid backend name 'Bad-Name'"):
        register_backend_manifest(manifest)
