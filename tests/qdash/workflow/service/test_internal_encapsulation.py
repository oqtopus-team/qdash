"""Code under ``service/_internal`` reaches no private member of another object.

A module may read and set the private members of ``self`` or ``cls`` only. State another
object owns goes through that object's own methods and properties, so its invariants
live in one place. Dunder attributes such as ``obj.__class__`` are not private members.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

INTERNAL_ROOT = (
    Path(__file__).resolve().parents[4] / "src" / "qdash" / "workflow" / "service" / "_internal"
)
_OWN_RECEIVERS = frozenset({"self", "cls"})


def foreign_private_accesses(source: str) -> list[str]:
    """``line: expression`` of every private attribute reached through another object."""
    return [
        f"{node.lineno}: {ast.unparse(node)}"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute)
        and node.attr.startswith("_")
        and not node.attr.startswith("__")
        and not (isinstance(node.value, ast.Name) and node.value.id in _OWN_RECEIVERS)
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("runtime._foo", ["1: runtime._foo"]),
        ("self._runner._bar", ["1: self._runner._bar"]),
        ("session._init()", ["1: session._init"]),
        ("runtime._state = 1", ["1: runtime._state"]),
        ("make()._cache", ["1: make()._cache"]),
    ],
)
def test_detector_reports_private_members_of_other_objects(
    source: str, expected: list[str]
) -> None:
    assert foreign_private_accesses(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "self._foo",
        "self._foo = 1",
        "cls._bar",
        "obj.__class__",
        "runtime.__dict__",
        "runtime.public_method()",
        "self._runner.public",
    ],
)
def test_detector_allows_own_private_members_dunders_and_public_members(source: str) -> None:
    assert foreign_private_accesses(source) == []


def test_internal_modules_reach_no_private_member_of_another_object() -> None:
    paths = sorted(INTERNAL_ROOT.rglob("*.py"))
    assert paths, f"no modules found under {INTERNAL_ROOT}"
    violations = [
        f"{path.relative_to(INTERNAL_ROOT)}:{access}"
        for path in paths
        for access in foreign_private_accesses(path.read_text(encoding="utf-8"))
    ]
    assert violations == []
