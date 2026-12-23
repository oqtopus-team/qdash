"""Strict readers for the JSON and YAML documents the backend loads.

LabOne Q device setup descriptors are YAML and serialized QPUs are JSON. Both readers refuse a
key repeated in one mapping, which ``json.loads`` and PyYAML would otherwise resolve silently
by keeping the last value, and both return the document's top-level mapping.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Hashable
from typing import TYPE_CHECKING, Any

from typing_extensions import override

if TYPE_CHECKING:
    from pathlib import Path

    import yaml


class LabOneQConfigError(ValueError):
    """A LabOne Q configuration file or option cannot be used by the backend."""


class DuplicateKeyError(ValueError):
    """A mapping in a document defines the same key twice."""

    def __init__(self, key: object, location: str = "") -> None:
        """Record the repeated ``key`` and, for YAML, where it appears."""
        super().__init__(f"duplicate key {key!r} {location}".strip())
        self.key = key
        self.location = location


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(key)
        result[key] = value
    return result


@functools.cache
def _unique_key_yaml_loader() -> type[yaml.SafeLoader]:
    """Return a ``yaml.SafeLoader`` subclass that refuses a key repeated in one mapping.

    It is built on first use so importing this module does not import PyYAML.
    """
    import yaml

    class UniqueKeySafeLoader(yaml.SafeLoader):
        @override
        def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
            seen: set[Any] = set()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                key = self.construct_object(key_node, deep=deep)
                if not isinstance(key, Hashable):
                    continue  # SafeLoader reports the unhashable key itself.
                if key in seen:
                    raise DuplicateKeyError(key, f"at line {key_node.start_mark.line + 1}")
                seen.add(key)
            return super().construct_mapping(node, deep=deep)

    return UniqueKeySafeLoader


def parse_json(text: str, source: str) -> dict[str, Any]:
    """Parse a JSON document whose top level is an object.

    Raises:
        LabOneQConfigError: If it is not valid JSON, repeats a key, or is not an object.

    """
    try:
        loaded = json.loads(text, object_pairs_hook=_unique_json_object)
    except DuplicateKeyError as e:
        raise LabOneQConfigError(f"{source} defines key {e.key!r} twice") from e
    except json.JSONDecodeError as e:
        raise LabOneQConfigError(f"{source} is not valid JSON: {e}") from e
    if not isinstance(loaded, dict):
        raise LabOneQConfigError(f"{source} must hold an object at the top level")
    return loaded


def parse_yaml(text: str, source: str) -> dict[str, Any]:
    """Parse a YAML document whose top level is a mapping.

    Raises:
        LabOneQConfigError: If it is not valid YAML, repeats a key, or is not a mapping.

    """
    import yaml

    try:
        loaded = yaml.load(text, Loader=_unique_key_yaml_loader())  # noqa: S506
    except DuplicateKeyError as e:
        raise LabOneQConfigError(f"{source} defines key {e.key!r} twice ({e.location})") from e
    except yaml.YAMLError as e:
        raise LabOneQConfigError(f"{source} is not valid YAML: {e}") from e
    if not isinstance(loaded, dict):
        raise LabOneQConfigError(f"{source} must hold a mapping at the top level")
    return loaded


def read_text(path: Path, what: str) -> str:
    """Return the UTF-8 text of ``path``.

    Raises:
        LabOneQConfigError: If the file does not exist or cannot be read.

    """
    if not path.is_file():
        raise LabOneQConfigError(f"The {what} {path} does not exist")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise LabOneQConfigError(f"Cannot read the {what} {path}: {e}") from e
