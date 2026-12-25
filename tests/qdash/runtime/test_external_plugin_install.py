"""An external plugin built on ``qdash-plugin-sdk`` installs as a wheel and is discovered.

The test writes a minimal plugin wheel (a backend, one task, and a ``qdash.plugins`` entry
point), installs it with ``uv pip install --target``, and asks a fresh interpreter with that
directory on its path what QDash discovers. The plugin appears next to the workspace
``qubex_emulator`` plugin, and its task loads through the workflow's task loader, exactly as after
``pip install my-lab-plugin`` into the QDash environment.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

DIST = "qdash_lab_example"
VERSION = "0.1.0"

PLUGIN_SOURCE = """
from qdash.plugin_sdk import BackendManifest, BackendSpec, PluginSpec

PLUGIN = PluginSpec(
    id="lab-example",
    name="Lab example",
    version="0.1.0",
    sdk_api_version="1.3.0",
    backends=(
        BackendSpec(
            name="lab_example",
            adapter="qdash_lab_example.backend:LabBackend",
            manifest=BackendManifest(name="lab_example", label="Lab example"),
            task_modules=("qdash_lab_example.tasks",),
        ),
    ),
)
"""

BACKEND_SOURCE = """
from typing_extensions import override

from qdash.plugin_sdk import BaseBackend


class LabBackend(BaseBackend):
    name = "lab_example"

    def __init__(self, config):
        self._connected = False

    @override
    def connect(self):
        self._connected = True

    @override
    def get_instance(self):
        return self
"""

TASKS_SOURCE = """
from typing_extensions import override

from qdash.plugin_sdk import BaseTask, PostProcessResult, RunResult


class CheckLab(BaseTask):
    name = "CheckLab"
    backend = "lab_example"
    task_type = "qubit"

    @override
    def run(self, backend, qid):
        return RunResult(raw_result=1.0)

    @override
    def postprocess(self, backend, qid, run_result):
        return PostProcessResult(output_parameters=self.output_parameters)
"""

PROBE = """
import json
import sys

from qdash.common.plugins import discover_plugins, iter_backend_specs
from qdash.plugin_sdk import BaseTask
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded

ensure_backend_tasks_loaded("lab_example")
print(json.dumps({
    "plugins": sorted(plugin.id for plugin in discover_plugins()),
    "backends": sorted(backend.name for _plugin, backend in iter_backend_specs()),
    "tasks": sorted(BaseTask.registry.get("lab_example", {})),
    "origin": sys.modules["qdash_lab_example"].__file__,
}))
"""


def _record_line(name: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    return f"{name},sha256={digest},{len(data)}"


def build_wheel(out_dir: Path) -> Path:
    """A valid ``py3-none-any`` wheel of the example plugin, written without a build backend."""
    dist_info = f"{DIST}-{VERSION}.dist-info"
    files = {
        f"{DIST}/__init__.py": b"",
        f"{DIST}/plugin.py": PLUGIN_SOURCE.encode(),
        f"{DIST}/backend.py": BACKEND_SOURCE.encode(),
        f"{DIST}/tasks.py": TASKS_SOURCE.encode(),
        f"{dist_info}/METADATA": (
            "Metadata-Version: 2.1\nName: qdash-lab-example\n"
            f"Version: {VERSION}\nRequires-Dist: qdash-plugin-sdk\n"
        ).encode(),
        f"{dist_info}/WHEEL": (
            b"Wheel-Version: 1.0\nGenerator: qdash-tests\nRoot-Is-Purelib: true\n"
            b"Tag: py3-none-any\n"
        ),
        f"{dist_info}/entry_points.txt": (
            b"[qdash.plugins]\nlab-example = qdash_lab_example.plugin:PLUGIN\n"
        ),
    }
    record = [_record_line(name, data) for name, data in files.items()]
    record.append(f"{dist_info}/RECORD,,")
    files[f"{dist_info}/RECORD"] = ("\n".join(record) + "\n").encode()
    wheel = out_dir / f"{DIST}-{VERSION}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return wheel


def test_an_installed_external_plugin_is_discovered(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required to install the example plugin wheel")
    wheel = build_wheel(tmp_path)
    target = tmp_path / "site"
    installed = subprocess.run(  # noqa: S603 - the uv executable with fixed arguments
        [
            uv, "pip", "install", "--no-deps", "--offline", "--target", str(target),
            "--python", sys.executable, str(wheel),
        ],
        capture_output=True,
        text=True,
        check=False,
    )  # fmt: skip
    assert installed.returncode == 0, installed.stderr
    assert (target / f"{DIST}-{VERSION}.dist-info" / "entry_points.txt").is_file()

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(target), *filter(None, [env.get("PYTHONPATH", "")])])
    env.pop("CALIB_TASKS_EXTRA_PATHS", None)
    # Importing the workflow initializes the repository; ENV=test keeps it off the network.
    env["ENV"] = "test"
    probe = subprocess.run(  # noqa: S603 - this interpreter with a fixed probe
        [sys.executable, "-c", PROBE],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=tmp_path,
    )
    assert probe.returncode == 0, probe.stderr
    report = json.loads(probe.stdout.strip().splitlines()[-1])
    assert "lab-example" in report["plugins"]
    assert "lab_example" in report["backends"]
    # The external plugin is discovered beside the installed ones, not instead of them.
    if importlib.util.find_spec("qdash_qubex_emulator") is not None:
        assert "qubex_emulator" in report["plugins"]
        assert "qubex_emulator" in report["backends"]
    assert report["tasks"] == ["CheckLab"]
    assert Path(report["origin"]).is_relative_to(target)
