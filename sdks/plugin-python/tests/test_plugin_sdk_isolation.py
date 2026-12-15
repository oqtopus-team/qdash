"""qdash.plugin_sdk imports and works with nothing but its own source and Pydantic.

The probe runs in a fresh interpreter whose ``sys.path`` keeps no other source directory of
this repository, so the ``qdash`` namespace holds only ``plugin_sdk``, and an import hook
refuses the QDash server modules and the server's heavy dependencies.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SDK_SRC = REPO_ROOT / "sdks/plugin-python/src"
BLOCKED = (
    "qdash.agent",
    "qdash.api",
    "qdash.calibration",
    "qdash.client",
    "qdash.common",
    "qdash.datamodel",
    "qdash.dbmodel",
    "qdash.repository",
    "qdash.sdk",
    "qdash.workflow",
    "netCDF4",
    "numpy",
    "pendulum",
    "kaleido",
    "matplotlib",
    "pint",
    "plotly",
    "prefect",
    "pymongo",
    "qubex",
    "qdash_qubex",
    "qdash_qubex_emulator",
)

PROBE = """
import importlib.abc
import json
import logging
import sys
from pathlib import Path

repo_root, sdk_src, blocked = Path(sys.argv[1]), sys.argv[2], tuple(json.loads(sys.argv[3]))


environment = Path(sys.prefix).resolve()


def keep(entry):
    # The environment may live inside the checkout (.venv); its editable installs add the
    # other source trees of this repository, which are dropped.
    path = Path(entry).resolve()
    inside = lambda root: path == root or root in path.parents
    return inside(environment) or not inside(repo_root)


sys.path[:] = [sdk_src, *(entry for entry in sys.path if entry and keep(entry))]


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if any(name == module or name.startswith(module + ".") for module in blocked):
            raise ImportError(f"blocked import of {name}")
        return None


sys.meta_path.insert(0, Blocker())

import qdash
import qdash.plugin_sdk as sdk
from qdash.plugin_sdk.figures import figure_role_suffix
from qdash.plugin_sdk.quality_warnings import frequency_edge_warning

params = sdk.ParameterDef(name="t1", unit=sdk.Unit.us, description="T1 time")


class Task(sdk.BaseTask):
    name = "IsolatedTask"
    backend = "isolated"
    task_type = "qubit"
    input_spec = sdk.inputs(params.optional())
    output_spec = sdk.outputs(params)
    run_spec = {"delays": sdk.RunParameterSpec(value_type="range", default=(0, 10, 5))}

    def preprocess(self, backend, qid):
        return sdk.PreProcessResult()

    def run(self, backend, qid):
        return sdk.RunResult(raw_result=None)

    def postprocess(self, backend, execution_id, run_result, qid):
        return sdk.PostProcessResult(output_parameters=self.output_parameters)

    def batch_run(self, backend, qids):
        raise NotImplementedError


task = Task()
artifact = sdk.set_figure_role(
    sdk.FigureArtifact(png_bytes=sdk.PNG_SIGNATURE + b"data", plotly_json={"data": []}),
    "marked",
)
result = sdk.PostProcessResult(
    output_parameters=task.output_parameters,
    figures=[object(), artifact, {"data": [], "layout": {}}, sdk.PNG_SIGNATURE],
)
Generated = sdk.make_task(
    lambda backend, qid: {"t1": 12.5},
    name="IsolatedFunctionTask",
    backend="isolated",
    output_spec=sdk.outputs(params),
    module="isolated_tasks",
)
generated = Generated()
generated_result = generated.postprocess(None, "e", generated.run(None, "0"), "0")
catalog = sdk.build_plugin_task_catalog("isolated", [Task, Generated])
try:
    sdk.RunParameterModel(value_type="np.linspace", value=(0, 1, 3)).get_value()
    linspace = "evaluated"
except ImportError:
    linspace = "needs numpy"
fallback = logging.getLogger("isolated")


class IsolatedRawData(sdk.NetCDFDataModel):
    data: sdk.NDArray


try:
    IsolatedRawData(data=[1.0])
    raw_data = "validated"
except ImportError:
    raw_data = "needs numpy"

print(json.dumps({
    "namespace": [str(Path(entry).resolve()) for entry in qdash.__path__],
    "registered": sorted(sdk.BaseTask.registry["isolated"]),
    "delays": list(task.run_parameters["delays"].get_value()),
    "generated": generated_result.output_parameters["t1"].value,
    "catalog": [entry["name"] for entry in catalog["backends"]["isolated"]],
    "converted": sdk.convert_unit(25.5, "us", "ns"),
    "figures": len(result.figures),
    "figure_role": figure_role_suffix(artifact),
    "linspace": linspace,
    "raw_data": raw_data,
    "qid": sdk.resolve_qid("3-4", "target"),
    "run_logger": sdk.run_logger(fallback) is fallback,
    "manifest": sdk.BackendManifest(name="isolated").wiring_path("chip") is None,
    "edge_warning": frequency_edge_warning(7.0, 7.0, 7.5, range_name="window").code,
    "plugin": sdk.PluginSpec(
        id="isolated",
        name="Isolated",
        version="0.1.0",
        sdk_api_version=sdk.PLUGIN_SDK_API_VERSION,
        backends=(
            sdk.BackendSpec(
                name="isolated",
                adapter="isolated.backend:Backend",
                manifest=sdk.BackendManifest(name="isolated"),
                task_modules=("isolated.tasks",),
                task_catalog="isolated.catalog:CATALOG",
            ),
        ),
        schedulers=(sdk.SchedulerSpec(name="isolated-1q", target="isolated.s:S"),),
        hooks=(sdk.HookSpec(name="isolated-hook", target="isolated.h:hook"),),
    ).id,
    "event": sdk.TaskFailedEvent(task_name="CheckT1", qid="0", error="boom").event_type,
    "sdk_api_version": sdk.PLUGIN_SDK_API_VERSION,
    "specs": sdk.BackendManifest(
        name="isolated",
        capabilities=(
            sdk.ConfigTreeSpec(root_resolver=lambda: None),
            sdk.ParameterYamlSyncSpec(),
            sdk.MuxLayoutSpec(requirement="any layout"),
        ),
    ).mux_layout_requirement,
    "loaded": sorted(
        name for name in sys.modules
        if any(name == module or name.startswith(module + ".") for module in blocked)
    ),
}))
"""


def test_plugin_sdk_imports_without_the_server_or_its_dependencies() -> None:
    completed = subprocess.run(  # noqa: S603 - fixed interpreter and probe source
        [sys.executable, "-I", "-c", PROBE, str(REPO_ROOT), str(SDK_SRC), json.dumps(BLOCKED)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report == {
        "namespace": [str((SDK_SRC / "qdash").resolve())],
        "registered": ["IsolatedFunctionTask", "IsolatedTask"],
        "delays": [0, 5],
        "generated": 12.5,
        "catalog": ["IsolatedFunctionTask", "IsolatedTask"],
        "converted": 25500.0,
        "figures": 4,
        "figure_role": "marked",
        "linspace": "needs numpy",
        "raw_data": "needs numpy",
        "qid": "4",
        "run_logger": True,
        "manifest": True,
        "edge_warning": "frequency_near_window_edge",
        "plugin": "isolated",
        "event": "task.failed",
        "sdk_api_version": "1.0.0",
        "specs": "any layout",
        "loaded": [],
    }
