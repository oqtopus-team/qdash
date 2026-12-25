"""The modules the API imports load without qubex, Prefect, or the QDash API and workflow.

The probe runs in a fresh interpreter, because this suite's conftest replaces Prefect with a
stub and other tests import the workflow. An import hook refuses the blocked modules, so an
import that reaches one fails the probe instead of passing silently.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

BLOCKED = (
    "qubex",
    "qxcore",
    "prefect",
    "qdash.api",
    "qdash.workflow",
    "qdash_qubex.backend",
    "qdash_qubex.tasks",
)

PROBE = """
import importlib.abc
import json
import sys

blocked = tuple(json.loads(sys.argv[1]))


class Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if any(name == prefix or name.startswith(prefix + ".") for prefix in blocked):
            raise ImportError(f"blocked import of {name}")
        return None


sys.meta_path.insert(0, Refuse())

import qdash_qubex
import qdash_qubex.config.mux_mapping
import qdash_qubex.config.params_updater
import qdash_qubex.config.paths
import qdash_qubex.config.preflight
import qdash_qubex.device_topology
import qdash_qubex.params
import qdash_qubex.reanalysis
import qdash_qubex.task_catalog_helpers
import qdash_qubex.units
from qdash_qubex.manifest import MANIFEST
from qdash_qubex.plugin import PLUGIN

print(
    json.dumps(
        {
            "name": MANIFEST.name,
            "config_tree": MANIFEST.config_tree is not None,
            "plugin_manifest": PLUGIN.backends[0].manifest is MANIFEST,
        }
    )
)
"""


def test_api_layer_imports_without_backend_runtime_or_qdash_layers() -> None:
    result = subprocess.run(  # noqa: S603 - fixed probe run with this interpreter
        [sys.executable, "-c", PROBE, json.dumps(BLOCKED)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "ENV": "test"},
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {
        "name": "qubex",
        "config_tree": True,
        "plugin_manifest": True,
    }
