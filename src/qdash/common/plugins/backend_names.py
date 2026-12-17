"""The backend name rule shared by the API, the worker, and plugin diagnostics.

A backend name is a lowercase identifier: a lowercase letter followed by lowercase letters,
digits, or underscores. The worker's backend registry, the API's manifest registry, and
``qdash plugins doctor`` must agree on it, so it lives here rather than in either side.
"""

from __future__ import annotations

import re
from typing import Final, TypeGuard

__all__ = [
    "BACKEND_NAME_PATTERN",
    "invalid_backend_name_message",
    "is_valid_backend_name",
    "validate_backend_name",
]

BACKEND_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*$")


def is_valid_backend_name(name: object) -> TypeGuard[str]:
    """Return whether ``name`` is a string that is a valid backend name."""
    return isinstance(name, str) and BACKEND_NAME_PATTERN.fullmatch(name) is not None


def invalid_backend_name_message(name: object) -> str:
    """Return the error message for an invalid backend name."""
    return (
        f"Invalid backend name {name!r}: a backend name must be a lowercase "
        "identifier such as 'my_backend'"
    )


def validate_backend_name(name: object) -> str:
    """Return ``name`` if it is a valid backend name, else raise ``ValueError``."""
    if is_valid_backend_name(name):
        return name
    raise ValueError(invalid_backend_name_message(name))
