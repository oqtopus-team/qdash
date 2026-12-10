"""QDash core installs and runs without the qdash-qubex and qdash-qubex-emulator plugins.

The plugins are the ``qubex`` extra of the root project, ``qdash-api``, and
``qdash-workflow``, never a required dependency. The probe runs in a fresh interpreter in
which an import hook refuses the plugins and the qubex library, and entry point discovery
returns no ``qdash.*`` entry point, as in an environment synced without the extra.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DISTRIBUTIONS = ("qdash-qubex", "qdash-qubex-emulator")
PYPROJECTS = (
    "pyproject.toml",
    "src/qdash/api/pyproject.toml",
    "src/qdash/workflow/pyproject.toml",
)
BLOCKED = ("qdash_qubex", "qdash_qubex_emulator", "qubex")

PROBE = """
import importlib.abc
import importlib.metadata
import json
import sys
from pathlib import Path

config_dir, blocked = Path(sys.argv[1]), tuple(json.loads(sys.argv[2]))


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if any(name == module or name.startswith(module + ".") for module in blocked):
            raise ImportError(f"blocked import of {name}")
        return None


sys.meta_path.insert(0, Blocker())

_entry_points = importlib.metadata.entry_points


def entry_points(**params):
    found = _entry_points(**params)
    if isinstance(found, importlib.metadata.EntryPoints):
        return importlib.metadata.EntryPoints(
            entry_point for entry_point in found if not entry_point.group.startswith("qdash.")
        )
    return found


importlib.metadata.entry_points = entry_points

from qdash.common.config.loader import ConfigLoader

ConfigLoader._CONFIG_DIR = config_dir
ConfigLoader.clear_cache()

import qdash.common.config.plugins as plugins_config
from qdash.api.lib.backend_manifest import get_backend_manifest, list_registered_backend_manifests
from qdash.plugin_sdk import BackendManifest
from qdash.workflow.backends.registry import available_backends
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded
from qdash.workflow.engine.scheduler.registry import available_scheduler_plugins
from qdash.plugin_sdk import BaseTask

explicit = get_backend_manifest("custom_lab")
default = get_backend_manifest()
ensure_backend_tasks_loaded("custom_lab")

print(json.dumps({
    "default_backend": plugins_config.get_default_backend(),
    "manifest_type": type(explicit).__name__,
    "is_manifest": isinstance(explicit, BackendManifest) and isinstance(default, BackendManifest),
    "manifest_name": explicit.name,
    "default_manifest_name": default.name,
    "config_tree": explicit.config_tree,
    "parameter_yaml_sync": explicit.parameter_yaml_sync,
    "manifests": sorted(list_registered_backend_manifests()),
    "backends": list(available_backends()),
    "schedulers": list(available_scheduler_plugins()),
    "tasks": sorted(BaseTask.registry.get("custom_lab", {})),
    "loaded": sorted(
        name for name in sys.modules
        if any(name == module or name.startswith(module + ".") for module in blocked)
    ),
}))
"""


def _required_dependency_names(pyproject: str) -> set[str]:
    data = tomllib.loads((REPO_ROOT / pyproject).read_text(encoding="utf-8"))
    names: set[str] = set()
    for requirement in data["project"]["dependencies"]:
        name = requirement.split(";", 1)[0]
        for separator in ("[", "=", "<", ">", "!", "~", " "):
            name = name.split(separator, 1)[0]
        names.add(name.strip().lower().replace("_", "-"))
    return names


@pytest.mark.parametrize("pyproject", PYPROJECTS)
def test_plugins_are_not_required_dependencies(pyproject: str) -> None:
    required = _required_dependency_names(pyproject)

    assert required.isdisjoint(PLUGIN_DISTRIBUTIONS), (
        f"{pyproject} lists {sorted(required & set(PLUGIN_DISTRIBUTIONS))} in "
        "[project].dependencies. The Qubex plugins belong in the `qubex` extra so QDash core "
        "installs without them."
    )


@pytest.mark.parametrize("pyproject", PYPROJECTS)
def test_qubex_extra_installs_both_plugins(pyproject: str) -> None:
    data = tomllib.loads((REPO_ROOT / pyproject).read_text(encoding="utf-8"))
    extra = data["project"]["optional-dependencies"]["qubex"]
    names = {requirement.split("[", 1)[0] for requirement in extra}

    assert names == set(PLUGIN_DISTRIBUTIONS)


def test_core_runs_without_plugins(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app/plugins.yaml").write_text(
        "default_backend: custom_lab\nbackends:\n  custom_lab:\n    description: Lab\n",
        encoding="utf-8",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DEFAULT_BACKEND", "CALIB_TASKS_EXTRA_PATHS"}
    }

    completed = subprocess.run(  # noqa: S603 - fixed interpreter and probe source
        [sys.executable, "-c", PROBE, str(tmp_path), json.dumps(BLOCKED)],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO_ROOT,
        env=env,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report == {
        "default_backend": "custom_lab",
        "manifest_type": "BackendManifest",
        "is_manifest": True,
        "manifest_name": "custom_lab",
        "default_manifest_name": "custom_lab",
        "config_tree": False,
        "parameter_yaml_sync": False,
        "manifests": [],
        "backends": [],
        "schedulers": ["resource-conflict-1q", "resource-conflict-2q"],
        "tasks": [],
        "loaded": [],
    }
