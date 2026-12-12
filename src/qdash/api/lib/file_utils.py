"""Shared file path validation utilities for QDash API."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import unquote

from qdash.api.lib.errors import ValidationError

if TYPE_CHECKING:
    from pathlib import Path


def validate_relative_path(relative_path: str, base_path: Path) -> Path:
    """Validate relative path to prevent path traversal attacks.

    Decodes URL-encoded characters before validation to prevent
    bypass via encoded sequences (e.g. ``%2e%2e``).

    Args:
    ----
        relative_path: Relative path from base_path
        base_path: The base directory that the path must stay within

    Returns:
    -------
        Resolved absolute path

    Raises:
    ------
        ValidationError: If validation fails (path traversal or outside base)

    """
    decoded_path = unquote(relative_path)

    if ".." in decoded_path:
        raise ValidationError("Path traversal detected")

    target_path = (base_path / decoded_path).resolve()

    if not target_path.is_relative_to(base_path.resolve()):
        raise ValidationError("Path outside allowed directory")

    return target_path
