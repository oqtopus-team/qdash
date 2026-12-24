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
