"""A plugin passes its manifest only the fields of the SDK version it declares.

A worker may install a plugin next to the oldest SDK the plugin accepts, where an unknown
``BackendManifest`` field raises ``TypeError`` on import.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from qdash.plugin_sdk.compatibility import parse_semver

ROOT = Path(__file__).resolve().parents[2]
ADDED_FIELDS = {"default_two_qubit_planner": "1.5.0"}
MANIFESTS = sorted(
    [*ROOT.glob("plugins/*/src/*/manifest.py"), *ROOT.glob("examples/*/src/*/manifest.py")]
)


@pytest.mark.parametrize("path", MANIFESTS, ids=lambda path: path.parent.name)
def test_a_manifest_sets_no_field_newer_than_the_declared_sdk(path: Path) -> None:
    declared = re.search(
        r'^REQUIRED_SDK_API_VERSION.*"([\d.]+)"',
        path.with_name("plugin.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert declared is not None
    fields = {
        keyword.arg
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "BackendManifest"
        for keyword in node.keywords
    }

    assert "name" in fields
    too_new = {
        name
        for name, added in ADDED_FIELDS.items()
        if name in fields and parse_semver(declared[1]) < parse_semver(added)
    }
    assert too_new == set()
