"""Deep, read-only copies of the JSON-like values plugin specs and decisions hold."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from types import MappingProxyType


def freeze(value: object, *, copy_leaves: bool = False) -> object:
    """Return a deep, read-only copy of JSON-like ``value``.

    Mappings become ``MappingProxyType``, lists and tuples become tuples, and sets and
    frozensets become frozensets, recursively.
    Array-likes with ``tolist`` (such as NumPy arrays and scalars) are copied through
    ``tolist()`` so the caller's buffer is not shared, and ``bytearray`` becomes ``bytes``.
    Any other value is kept as is, or deep-copied with ``copy_leaves``, so a later change to
    the caller's object does not reach the copy either.
    """
    if isinstance(value, Mapping):
        return MappingProxyType(
            {key: freeze(item, copy_leaves=copy_leaves) for key, item in value.items()}
        )
    if isinstance(value, list | tuple):
        return tuple(freeze(item, copy_leaves=copy_leaves) for item in value)
    if isinstance(value, set | frozenset):
        return frozenset(freeze(item, copy_leaves=copy_leaves) for item in value)
    if isinstance(value, str | bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        converted = tolist()
        if converted is not value:
            return freeze(converted, copy_leaves=copy_leaves)
    return copy.deepcopy(value) if copy_leaves else value
