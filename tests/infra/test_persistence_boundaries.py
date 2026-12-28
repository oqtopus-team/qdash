"""The Agent and the workflow engine reach MongoDB only through ``qdash.repository``.

These packages import repository protocols and implementations; a direct import of a
``qdash.dbmodel`` document, query helper or initializer couples them to the storage layer.
"""

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_BOUNDED_PACKAGES = ("src/qdash/agent", "src/qdash/workflow")


def _dbmodel_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
            if node.module == "qdash.dbmodel" or node.module.startswith("qdash.dbmodel."):
                found.append(f"{node.lineno}: from {node.module}")
            elif node.module == "qdash" and any(alias.name == "dbmodel" for alias in node.names):
                found.append(f"{node.lineno}: from qdash import dbmodel")
        elif isinstance(node, ast.Import):
            found.extend(
                f"{node.lineno}: import {alias.name}"
                for alias in node.names
                if alias.name == "qdash.dbmodel" or alias.name.startswith("qdash.dbmodel.")
            )
    return found


@pytest.mark.parametrize("package", _BOUNDED_PACKAGES)
def test_package_does_not_import_dbmodel(package: str) -> None:
    violations = {
        str(path.relative_to(REPO_ROOT)): imports
        for path in sorted((REPO_ROOT / package).rglob("*.py"))
        if (imports := _dbmodel_imports(path))
    }

    assert violations == {}, "Route these through qdash.repository instead"


_DBMODEL = REPO_ROOT / "src/qdash/dbmodel"
_DOCUMENT_PACKAGES = (
    "calibration",
    "execution",
    "hardware",
    "identity",
    "provenance",
    "workspace",
)
# What the ODM and PyMongo collections offer to read or write MongoDB.
_DATABASE_CALLS = frozenset(
    {
        "aggregate",
        "delete",
        "delete_many",
        "delete_one",
        "find",
        "find_all",
        "find_one",
        "find_one_and_update",
        "get_collection",
        "insert",
        "insert_many",
        "insert_one",
        "replace",
        "replace_one",
        "save",
        "update_many",
        "update_one",
        "upsert_by",
    }
)


def _database_calls(source: str) -> list[str]:
    return [
        f"{node.lineno}: {node.func.attr}()"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _DATABASE_CALLS
    ]


def test_document_modules_only_declare_schemas() -> None:
    """Documents hold fields, indexes, and in-memory helpers; repositories query them."""
    paths = [path for name in _DOCUMENT_PACKAGES for path in (_DBMODEL / name).rglob("*.py")]
    violations = {
        str(path.relative_to(REPO_ROOT)): calls
        for path in sorted(paths)
        if (calls := _database_calls(path.read_text(encoding="utf-8")))
    }

    assert len(paths) > len(_DOCUMENT_PACKAGES)
    assert violations == {}, "Move these queries to qdash.repository"


def test_database_calls_of_a_document_method_are_found() -> None:
    source = "class D(Document):\n    def f(cls):\n        return cls.find_one({}).run()\n"

    assert _database_calls(source) == ["3: find_one()"]
