"""The run's runtime plumbing reaches no private member of another object.

The plumbing is the service's runtime modules (the former ``service/_internal``), the
execution layer's barriers and run plumbing, and the two-qubit pair planning.

A module may read and set the private members of ``self`` or ``cls`` only. State another
object owns goes through that object's own methods and properties, so its invariants
live in one place. Dunder attributes such as ``obj.__class__`` are not private members.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).resolve().parents[4] / "src" / "qdash" / "workflow"
PLUMBING = (
    *(
        WORKFLOW / "service" / f"{name}.py"
        for name in (
            "execution_lifecycle",
            "flow_targets",
            "lifecycle",
            "plan_approval",
            "publication",
            "reservation",
            "round_checks",
            "run_identity",
            "runs",
            "runtime",
            "spec_conversion",
            "spec_runner",
            "topology",
            "types",
            "worker_factory",
        )
    ),
    *sorted((WORKFLOW / "service" / "flows").glob("*.py")),
    *sorted((WORKFLOW / "execution" / "barriers").glob("*.py")),
    *(
        WORKFLOW / "execution" / f"{name}.py"
        for name in (
            "dask_cluster",
            "failure_reports",
            "memory_logging",
            "settings",
            "task_finalization",
            "call_types",
        )
    ),
    WORKFLOW / "planning" / "pair_planning.py",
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


def test_the_plumbing_reaches_no_private_member_of_another_object() -> None:
    assert all(path.is_file() for path in PLUMBING), [p for p in PLUMBING if not p.is_file()]
    violations = [
        f"{path.relative_to(WORKFLOW)}:{access}"
        for path in PLUMBING
        for access in foreign_private_accesses(path.read_text(encoding="utf-8"))
    ]
    assert violations == []
