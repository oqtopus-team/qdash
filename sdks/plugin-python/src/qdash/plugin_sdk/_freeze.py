"""Deep, read-only copies of the JSON-like values plugin specs and decisions hold."""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping
from datetime import date, datetime, time, timedelta, timezone
from types import MappingProxyType
from typing import Any, cast, final
from zoneinfo import ZoneInfo

from typing_extensions import override

_IMMUTABLE_TYPES: frozenset[type] = frozenset(
    {
        type(None),
        bool,
        int,
        float,
        complex,
        str,
        bytes,
        date,
        timedelta,
    }
)
"""Types whose own instances never change; a subclass (a NumPy scalar, say) may differ."""


def _is_scalar(value: object) -> bool:
    """Whether ``value`` is a scalar that never changes. A ``datetime`` or ``time`` is one only
    without a time zone or with a standard one: another ``tzinfo`` may be mutable."""
    if type(value) in (datetime, time):
        zone = cast("datetime | time", value).tzinfo
        return zone is None or type(zone) in (timezone, ZoneInfo)
    return type(value) in _IMMUTABLE_TYPES


def freeze(value: object, *, copy_leaves: bool = False) -> object:
    """Return a deep, read-only copy of JSON-like ``value``.

    Mappings become ``MappingProxyType``, lists and tuples become tuples, and sets and
    frozensets become frozensets, recursively.
    Array-likes with ``tolist`` (such as NumPy arrays and scalars) are copied through
    ``tolist()`` so the caller's buffer is not shared, and ``bytearray`` becomes ``bytes``.
    Any other value is kept as is, or deep-copied with ``copy_leaves``, so a later change to
    the caller's object does not reach the copy either. An immutable scalar is never copied,
    nor is a :class:`FrozenSnapshot` that holds nothing else.
    """
    if _is_scalar(value):
        return value
    if isinstance(value, FrozenSnapshot) and value.shareable:
        return value.tree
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


@final
class FrozenSnapshot(Mapping[Any, Any]):
    """A deep, read-only copy of a mapping that several requests are made from.

    :func:`freeze` hands out the one ``tree`` while it is ``shareable``, so a request made
    from a snapshot copies nothing. A bare ``MappingProxyType`` gets no such treatment: it
    may wrap a dict its owner still changes. Nor does a snapshot with a mutable leaf, such as
    a parameter model: it is copied for each request, so that no two of them share the leaf.
    """

    __slots__ = ("shareable", "tree")

    def __init__(self, value: Mapping[Any, Any]) -> None:
        self.tree = cast("Mapping[Any, Any]", freeze(value, copy_leaves=True))
        self.shareable = _is_immutable(self.tree)

    @override
    def __getitem__(self, key: Any) -> Any:
        return self.tree[key]

    @override
    def __iter__(self) -> Iterator[Any]:
        return iter(self.tree)

    @override
    def __len__(self) -> int:
        return len(self.tree)


def _is_immutable(frozen: object) -> bool:
    """Whether nothing in ``frozen``, a value :func:`freeze` returned, can change."""
    if isinstance(frozen, MappingProxyType):
        return all(_is_immutable(item) for item in frozen.values())
    if type(frozen) in (tuple, frozenset):
        return all(_is_immutable(item) for item in cast("tuple[object, ...]", frozen))
    return _is_scalar(frozen)
